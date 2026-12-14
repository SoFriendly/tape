import asyncio
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from tape import Branch, Forecast, Memory
from tape.bell_pages import BellPages
from tape.play import START, play

ROOT = Path(__file__).resolve().parents[1]
MCP = importlib.util.find_spec("mcp") is not None


class AgentSDK(TestCase):
    def setUp(self):
        self.folder = self.enterContext(TemporaryDirectory())
        self.path = Path(self.folder) / "agent.cart"

    def test_before_after_across_pages_and_forks(self):
        with Memory(self.path) as memory:
            memory.record_many(
                ("run", {"status": i}, None, i % 2 == 0) for i in range(64)
            )
            memory.record("run", {"status": 64}, outcome={"code": 0})
            self.assertRaises(ValueError, memory.record, "edit", {"other": 0})
            self.assertRaises(
                ValueError,
                memory.record_many,
                [("run", {"status": 0}, None, True)] * 65,
            )
            self.assertEqual(len(memory), 65)
        raw = self.path.read_bytes()
        with Memory(self.path, read_only=True) as memory:
            self.assertEqual(memory.lookup("run", "status", side="before")["value"], 63)
            self.assertEqual(
                memory.lookup("run", "status", success=False, occurrence=2)["value"], 3
            )
            self.assertRaises(
                ValueError, memory.lookup, "run", "status", side="before", occurrence=1
            )
            self.assertRaises(PermissionError, memory.record, "run", {"status": 0})
            self.assertEqual(
                memory.ask("status after the first failed run?", model=None)[0][
                    "value"
                ],
                1,
            )
            root = Branch(memory, 63)
            child = root.fork()
            child.record({"status": 0}, [])
            self.assertEqual(memory.recall(64)[0]["status"], 64)
            self.assertEqual(child.recall(64)[0]["status"], 0)
            forecast = Forecast(memory, 10, lambda b, a: b.record({"status": a}, []))
            forecast.predict([["x", "y"], ["x", "z"]])
            self.assertEqual(forecast.simulations, 3)
        self.assertEqual(raw, self.path.read_bytes())

    @skipUnless(MCP, "install tape-memory[mcp]")
    def test_coding_agent_replay(self):
        run = subprocess.run(
            [sys.executable, ROOT / "examples/coding_agent_replay.py", self.path],
            capture_output=True,
            text=True,
            timeout=75,
            check=True,
        )
        data = json.loads(run.stdout)
        self.assertEqual(
            [hit["value"] for hit in data["handoff"]], [7, 579, "passed", 6]
        )
        self.assertEqual(data["turn"], 63)
        self.assertTrue(data["unchanged"])
        self.assertEqual(
            [case["passed"] for case in data["branches"]], [False, True, True]
        )
        self.assertFalse(data["reproduced"]["passed"])

    @skipUnless(MCP, "install tape-memory[mcp]")
    def test_bell_mcp_read_only(self):
        from tape.mcp_server import server

        with BellPages(self.path, codec="seek") as game:
            game.record(START, [])
            play(game, "water", "go well")
        before = self.path.read_bytes()
        mcp = server(self.path, bell=True)

        async def check():
            result = await mcp.call_tool(
                "bell_lookup", {"field": "state.player.location", "action": "go well"}
            )
            self.assertEqual(result[1]["value"], "well")

        asyncio.run(check())
        self.assertEqual(before, self.path.read_bytes())

    @skipUnless(MCP, "install tape-memory[mcp]")
    def test_direct_event_pages_mcp(self):
        from tape.mcp_server import server

        with Memory(self.path) as log:
            log.record_many(
                [
                    ("open", {"build": 1}, None, True),
                    ("build", {"build": 2}, None, False),
                ]
            )
        mcp = server(self.path, events=True)

        async def check():
            result = await mcp.call_tool(
                "event_lookup",
                {
                    "campaign": "session",
                    "author": "agent",
                    "field": "build",
                    "action": "build",
                    "side": "before",
                    "occurrence": 1,
                },
            )
            self.assertEqual(result[1]["value"], 1)

        asyncio.run(check())

    @skipUnless(MCP, "install tape-memory[mcp]")
    def test_handoff_fields(self):
        from tape.mcp_server import server

        with Memory(self.path) as log:
            log.record_many(
                [
                    ("open", {"build": 1}, None, True),
                    ("build", {"build": 2}, None, False),
                ]
            )
        mcp = server(self.path)

        async def check():
            queries = {
                side: {
                    "action": "build",
                    "field": "build",
                    "side": side,
                    "success": False,
                    "occurrence": 1,
                }
                for side in ["before", "after"]
            }
            raw = await mcp.call_tool(
                "handoff", {"queries": queries, "values_only": True}
            )
            self.assertEqual(raw[1], {"before": 1, "after": 2})
            audit = await mcp.call_tool("handoff", {"queries": queries})
            self.assertEqual(audit[1]["before"]["turn"], 1)
            self.assertEqual(audit[1]["after"]["value"], 2)

        asyncio.run(check())

    def test_log_privacy(self):
        raw = Path(self.folder) / "input.jsonl"
        rows = [
            {"type": "message", "content": "private"},
            {
                "type": "function_call",
                "call_id": "a",
                "name": "exec_command",
                "arguments": "private",
            },
            {
                "type": "function_call_output",
                "call_id": "a",
                "output": "private\nRan 3 tests in 1.0s\nOK",
            },
        ]
        raw.write_text(
            "".join(
                json.dumps({"type": "response_item", "payload": r}) + "\n" for r in rows
            )
        )
        subprocess.run(
            [sys.executable, ROOT / "examples/codex_session.py", raw, self.path],
            check=True,
            capture_output=True,
        )
        with Memory(self.path, read_only=True) as log:
            self.assertEqual(len(log), 1)
            self.assertNotIn("private", str(log.recall(0)))
            self.assertEqual(log.recall(0)[0]["tests"], 3)
