import json
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape.recorder import session


class TemporalRecorderTests(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = root.name

    def test_changes_and_reopen(self):
        with session(self.root, "campaign") as recorder:
            for event, name in [
                ("start", "Ada"),
                ("trade", "Bea"),
                ("open", "Bea"),
                ("trade", "Cal"),
            ]:
                recorder.append(
                    "tool",
                    json.dumps({"event": event, "state": {"owner": name}}),
                    tool="world",
                )
                recorder.append("assistant", "Next action?")
                recorder.append(
                    "tool",
                    json.dumps({"event": "tick", "state": {"owner": "other"}}),
                    tool="clock",
                )
        with session(self.root, "campaign") as recorder:
            result = recorder.lookup(event="open", field="owner", side="before")
            self.assertEqual((result["snapshot"], result["value"]), (3, "Bea"))
            self.assertEqual(
                recorder.lookup(event="trade", occurrence=2, field="owner")["value"],
                "Cal",
            )
            self.assertEqual(
                recorder.lookup(
                    event="trade", occurrence=1, field="owner", side="before"
                )["value"],
                "Ada",
            )
            self.assertEqual(
                recorder.lookup(event="start", field="owner", side="before")["status"],
                "no_snapshot",
            )
            self.assertEqual(
                recorder.lookup(event="open", field="coins")["status"], "missing_field"
            )
        with session(self.root, "different") as recorder:
            self.assertEqual(recorder.lookup(turn=0)["status"], "not_found")

    def test_previous_next_and_page(self):
        with session(self.root, "s") as recorder:
            recorder.append("user", "Wait.")
            recorder.append("tool", "x" * 10000 + "key 789", tool="terminal")
            recorder.append("assistant", "I found the key.")
            self.assertEqual(
                recorder.lookup(tool="terminal", contains="key", offset=-1)["text"],
                "Wait.",
            )
            self.assertEqual(
                recorder.lookup(tool="terminal", offset=1)["meta"]["role"], "assistant"
            )
            self.assertIn(
                "key 789", recorder.lookup(role="tool", contains="KEY")["text"]
            )
            self.assertEqual(recorder.lookup(turn=1, start=10000)["text"], "key 789")
            self.assertEqual(
                recorder.lookup(role="tool", field="owner")["status"], "no_snapshot"
            )
            self.assertEqual(recorder.lookup(turn=0, offset=-1)["status"], "not_found")
            with self.assertRaises(ValueError):
                recorder.lookup(turn=0, role="tool")
            with self.assertRaises(ValueError):
                recorder.lookup(limit=100000)


class AutoRecallTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from tape import classifier

        classifier.ensure_model()

    def setUp(self):
        from tape.auto_recall import context

        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.recorder = self.enterContext(session(root.name, "one"))
        self.ask = lambda q: context(self.recorder.memory, q, len(self.recorder.memory))

    def test_preference_update_and_current_question(self):
        from tape.auto_recall import context

        r = self.recorder
        r.append("user", "I prefer a window seat.")
        r.append("user", "I now prefer an aisle seat.")
        r.append("assistant", "I prefer seats near the exit.")
        q = "What seat do I prefer?"
        end = r.append("user", q)
        self.assertIn("aisle", context(r.memory, q, end))
        self.assertIn("window", self.ask("What seat did I first prefer?"))
        self.assertIn("aisle", self.ask("Book a seat for tomorrow."))
        self.assertFalse(self.ask("What day is today?"))
        self.assertFalse(self.ask("What is my seat password?"))
        r.append("user", "My hotel token is private.")
        self.assertFalse(self.ask("What was my hotel?"))

    def test_quiet_on_incidental_or_sparse_overlap(self):
        self.recorder.append("user", "My API reports slow requests.")
        self.recorder.append("user", "I need to check the dashboard.")
        self.recorder.append("user", "I prefer dark mode in the editor.")
        for prompt in (
            "Check the dashboard.",
            "Inspect my API again.",
            "What mode should my new router use for guest traffic isolation?",
            "Did we change editor mode during the network migration last week?",
            "I prefer dark mode in the editor.",
        ):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.ask(prompt), "")

    def test_specific_history_question_remains_available(self):
        self.recorder.append("user", "We chose violet for the dashboard banner.")
        self.assertIn("violet", self.ask("What did we choose for the dashboard banner?"))

    def test_ordinal_without_context_and_ambiguous_events(self):
        for e, n in [("spawn", 7), ("trade", 3), ("trade", 1)]:
            self.recorder.append(
                "tool",
                json.dumps({"event": e, "state": {"gold": n, "unrelated": "private"}}),
                tool="game",
            )
        result = self.ask("How many coins did I have before the second trade?")
        self.assertIn('"gold": 3', result)
        self.assertNotIn("unrelated", result)
        for q in (
            "How much gold after the trade?",
            "How much gold before spawn?",
            "How much gold after the third trade?",
            "How much gold before and after the first trade?",
        ):
            self.assertFalse(self.ask(q))


class EmbeddedRecorderTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from tape import classifier

        classifier.ensure_model()

    def test_public_hooks_and_reopen(self):
        from pathlib import Path

        from tape import Memory, Recorder
        from tape.recorder import Recorder as LegacyRecorder

        self.assertIs(Recorder, LegacyRecorder)
        with TemporaryDirectory() as root:
            path = Path(root) / "delivery.cart"
            with Memory(path) as archive:
                recorder = Recorder(archive)
                self.assertEqual(recorder.on_user("I prefer email receipts."), "")
                for event, window in [("booked", "9–11"), ("address_change", "13–15")]:
                    recorder.on_tool(
                        "dispatch",
                        {
                            "event": event,
                            "state": {"delivery_window": window, "other": "hidden"},
                        },
                        status="ok",
                    )
                recorder.on_assistant("Delivery updated.")
            with Memory(path) as archive:
                recorder = Recorder(archive)
                note = recorder.on_user(
                    "What was the delivery window before the address change?"
                )
                self.assertIn("9–11", note)
                self.assertNotIn("hidden", note)
                self.assertNotIn("13–15", note)
                self.assertNotIn("tape_recall", note)
                self.assertIn("email", recorder.on_user("Send receipts again."))
                self.assertEqual(
                    recorder.lookup(
                        tool="dispatch", event="address_change", field="delivery_window"
                    )["value"],
                    "13–15",
                )
                self.assertEqual(
                    recorder.lookup(role="assistant")["text"], "Delivery updated."
                )
                self.assertEqual(len(archive), 6)
