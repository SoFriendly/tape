import json
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from tape.fact_client import bind_fact, qwen_read, trace_change


def tool(name):
    return SimpleNamespace(
        name=name,
        description="full description",
        inputSchema={
            "type": "object",
            "required": ["field"],
            "properties": {
                "field": {"type": "string", "enum": ["event.player", "event.action"]},
                "turn": {
                    "anyOf": [{"type": "integer"}, {"type": "null"}],
                    "default": None,
                    "title": "Turn",
                },
            },
        },
    )


def call(name, args):
    return {"function": {"name": name, "arguments": args}}


class ReadRouting(unittest.TestCase):
    def route(self, calls):
        response = {
            "choices": [{"message": {"tool_calls": calls}}],
            "usage": {"total_tokens": 20},
        }
        fact = tool("fact")
        with patch(
            "tape.fact_client.urlopen",
            return_value=BytesIO(json.dumps(response).encode()),
        ) as request:
            result = qwen_read(
                [fact, tool("remember")], "What did I type on turn 42?", compact=True
            )
        self.assertEqual(fact.inputSchema, tool("fact").inputSchema)
        self.body = json.loads(request.call_args.args[0].data)
        return result

    def test_compact_read_only(self):
        raw = {"field": "event.action", "turn": 42}
        self.assertEqual(
            self.route([call("fact", json.dumps(raw))]),
            ("fact", raw, {"field": "event.player", "turn": 42}, 20),
        )
        self.assertEqual(
            self.body["messages"],
            [{"role": "user", "content": "What did I type on turn 42?"}],
        )
        (spec,) = self.body["tools"]
        self.assertEqual(spec["function"]["name"], "fact")
        params = spec["function"]["parameters"]
        self.assertEqual(params["required"], ["field"])
        self.assertEqual(params["properties"]["turn"], {"type": "integer"})
        self.assertEqual(
            params["properties"]["field"]["enum"], ["event.player", "event.action"]
        )

    def test_declines_unavailable_or_invalid_calls(self):
        valid = call("fact", {"field": "event.player"})
        for calls in (
            [],
            [{}],
            [valid, valid],
            [call("remember", {})],
            [call("find", {})],
            [call("fact", "[1]")],
            [call("fact", "{")],
        ):
            with self.subTest(calls=calls):
                self.assertIsNone(self.route(calls)[2])


class ChangeRouting(unittest.TestCase):
    def test_explicit_constraints(self):
        self.assertEqual(
            bind_fact("Was my first attempt successful?", {"action": "drink"}),
            {"field": "event.succeeded", "action": "drink", "occurrence": 1},
        )
        self.assertEqual(
            bind_fact(
                "When was my latest inventory change?", {"field": "state.inventory"}
            ),
            {"field": "state.inventory", "change": "any", "occurrence": "last"},
        )
        self.assertEqual(
            bind_fact(
                "What happened the second time my coin count went down?",
                {"field": "state.player.gold", "change": "decrease"},
            ),
            {"field": "state.inventory.coin", "change": "decrease", "occurrence": 2},
        )
        self.assertIsNone(
            bind_fact(
                "Show my first change and last change", {"field": "state.inventory"}
            )
        )

    def test_trace_requires_change(self):
        reader = SimpleNamespace(paths={"state.oath", "event.action"})
        with patch(
            "tape.fact_client.qwen_call",
            return_value=("fact", {"field": "state.oath", "turn": 3}, 21),
        ) as model:
            answer, _, tokens = trace_change(reader, "Tell me my oath")
        self.assertEqual(answer, {"status": "invalid"})
        self.assertEqual(tokens, 21)
        tool = model.call_args.args[0][0]
        self.assertEqual(
            tool.inputSchema["properties"]["field"]["enum"], ["state.oath"]
        )

    def test_explicit_span_anchor(self):
        reader = SimpleNamespace(
            paths={"state.inventory", "event.action"}, fact=lambda **kw: kw
        )
        question = "How long was my inventory unchanged around turn 1,234?"
        with patch(
            "tape.fact_client.qwen_call",
            return_value=("fact", {"field": "state.inventory"}, 42),
        ) as model:
            result, plan, tokens = trace_change(reader, question, span=True)
        self.assertEqual(
            result, {"turn": 1234, "field": "state.inventory", "span": True}
        )
        self.assertEqual(result, plan)
        self.assertEqual(tokens, 42)
        self.assertEqual(model.call_args.args[1], question)
        self.assertTrue(model.call_args.kwargs["force_single"])
        self.assertEqual(
            list(model.call_args.args[0][0].inputSchema["properties"]), ["field"]
        )
        with patch(
            "tape.fact_client.qwen_call",
            return_value=("fact", {"field": "state.inventory", "turn": 9}, 10),
        ):
            self.assertEqual(
                trace_change(reader, question, span=True)[0], {"status": "invalid"}
            )
        with patch("tape.fact_client.qwen_call", side_effect=AssertionError):
            self.assertEqual(
                trace_change(reader, "Compare turn 1 and turn 4", span=True)[0],
                {"status": "invalid"},
            )

    def test_duration_uses_one_call(self):
        reader = SimpleNamespace(
            paths={"state.inventory.key"}, actions=["take key"], fact=lambda **kw: kw
        )
        question = (
            "How long did I have the key after the first successful attempt to take it?"
        )
        args = {"field": "state.inventory.key", "action": "take key"}
        response = {
            "choices": [{"message": {"tool_calls": [call("fact", args)]}}],
            "usage": {"total_tokens": 28},
        }
        with patch(
            "tape.fact_client.urlopen",
            return_value=BytesIO(json.dumps(response).encode()),
        ) as request:
            answer, _, _ = trace_change(reader, question, span=True)
        body = json.loads(request.call_args.args[0].data)
        self.assertFalse(body["parallel_tool_calls"])
        self.assertEqual(body["tool_choice"]["function"]["name"], "fact")
        self.assertEqual(body["messages"], [{"role": "user", "content": question}])
        self.assertEqual(
            answer,
            args | {"span": True, "occurrence": 1, "succeeded": True, "offset": 0},
        )

    def test_held_requires_agreement_on_numbered_turn(self):
        reader = SimpleNamespace(
            paths={"state.inventory.bell"},
            inventory_paths=["state.inventory.bell"],
            fact=lambda **kw: kw,
        )
        for echo, valid in [
            ("30", True),
            (30, True),
            (31, False),
            (30.0, False),
            (False, False),
        ]:
            with (
                self.subTest(echo=echo),
                patch(
                    "tape.fact_client.qwen_call",
                    return_value=(
                        "fact",
                        {"field": "state.inventory.bell", "turn": echo},
                        12,
                    ),
                ),
            ):
                result, _, _ = trace_change(
                    reader, "Was I holding the bell on turn 30?", span="possession"
                )
                if valid:
                    self.assertEqual(
                        result,
                        {
                            "field": "state.inventory.bell",
                            "turn": 30,
                            "span": "possession",
                        },
                    )
                else:
                    self.assertEqual(result, {"status": "invalid"})
