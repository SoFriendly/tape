import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from tape import Memory, ToolPager


def group(*ids, name="inspect"):
    return [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": key,
                    "type": "function",
                    "function": {"name": name, "arguments": "{}"},
                }
                for key in ids
            ],
        }
    ] + [
        {"role": "tool", "tool_call_id": key, "content": key * 200}
        for key in reversed(ids)
    ]


class PagerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "tools.cart"
        self.history = (
            [
                {"role": "system", "content": "keep rules"},
                {"role": "user", "content": "keep task"},
            ]
            + group("a")
            + group("b")
            + group("c", "d")
        )

    def pager(self, log):
        return ToolPager(log, hot_groups=1, min_chars=100, epoch_chars=250)

    def test_batch_and_restart(self):
        history = deepcopy(self.history)
        with Memory(self.path) as log:
            pager = self.pager(log)
            self.assertEqual(pager.prepare(history[:6]), history[:6])
            compact = pager.prepare(history)
            self.assertEqual(compact[:3], history[:3])
            self.assertIn("p_0", compact[3]["content"])
            self.assertIn("p_1", compact[5]["content"])
            self.assertEqual(compact[6:], history[6:])
            self.assertEqual(pager.prepare(history), compact)
            self.assertEqual(len(log), 4)
            self.assertEqual(log.page_read("p_2"), "d" * 200)
            self.assertEqual(history, self.history)
        with Memory(self.path, read_only=True) as log:
            self.assertEqual(self.pager(log).prepare(history), compact)

    def test_changed_calls(self):
        with Memory(self.path) as log:
            pager = self.pager(log)
            pager.prepare(self.history)
            self.assertRaises(ValueError, pager.prepare, self.history[:6])
            changed = deepcopy(self.history)
            changed[2]["tool_calls"][0]["function"]["arguments"] = '{"other":1}'
            self.assertRaises(ValueError, pager.prepare, changed)
            changed = deepcopy(self.history)
            changed[3]["content"] = "conflicting result"
            self.assertRaises(ValueError, pager.prepare, changed)
            self.assertEqual(len(log), 4)

    def test_hidden_lengths_and_identical_prompts(self):
        prompts = []
        for i, output in enumerate(("secret 111" * 40, "secret 222" * 80)):
            with Memory(self.path.with_name(f"variant{i}.cart")) as log:
                history = deepcopy(self.history)
                history[3]["content"] = output
                prompts.append(self.pager(log).prepare(history))
                self.assertEqual(log.page_read("p_0"), output)
                self.assertNotIn("secret", str(prompts[-1]))
        self.assertEqual(prompts[0], prompts[1])

    def test_invalid_group(self):
        with Memory(self.path) as log:
            pager = self.pager(log)
            for history in (
                self.history[:-1],
                self.history + group("a"),
                self.history[3:],
            ):
                self.assertRaises(ValueError, pager.prepare, history)
            self.assertEqual(len(log), 0)

    def test_verify_and_protect_read(self):
        with Memory(self.path) as log:
            pager = ToolPager(log, hot_groups=0, min_chars=100, epoch_chars=1)
            history = self.history + group("e", name="page_read")
            self.assertEqual(pager.prepare(history)[-1], history[-1])
            with log._store.db as db:
                db.execute(
                    "UPDATE tool_outputs SET data=(SELECT data FROM tool_outputs WHERE turn=1) WHERE turn=0"
                )
            self.assertRaises(ValueError, pager.prepare, history)
            self.assertEqual(history[3]["content"], "a" * 200)


class FoldRepeatsTest(unittest.TestCase):
    def test_same_turn_only(self):
        messages = group("a") + group("b", "c") + group("d", name="other")
        for msg in messages:
            if msg["role"] == "tool":
                msg["content"] = "result" * 100
        messages[4]["content"] += "!"
        messages += [{"role": "user", "content": "Again?"}] + group("e")
        messages[-1]["content"] = messages[1]["content"]
        expected = deepcopy(messages)
        expected[3]["content"] = (
            "[TAPE: exact same output as tool result 1 in this turn.]"
        )
        result = ToolPager.fold_repeats(messages, tools={"inspect", "other"})
        self.assertEqual(result, expected)
        self.assertEqual(messages[3]["content"], messages[1]["content"])
        self.assertEqual(ToolPager.fold_repeats(messages, tools=set()), messages)
        self.assertEqual(
            ToolPager.fold_repeats(messages[2:], tools={"inspect"}), messages[2:]
        )
        with self.assertRaises(ValueError):
            ToolPager.fold_repeats(messages, tools="inspect")

    def test_keep_small_outputs_and_page_reads(self):
        for name, content in (("page_read", "full" * 200), ("inspect", "[]")):
            messages = group("a", name=name) + group("b", name=name)
            messages[1]["content"] = messages[3]["content"] = content
            self.assertEqual(
                ToolPager.fold_repeats(messages, tools={name}, min_chars=1), messages
            )
