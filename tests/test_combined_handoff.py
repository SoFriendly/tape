import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.host import before_answer, combined_context
from tape.personal import Personal
from tape.recorder import session
from tape.review import Findings


class TestCombined(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.local = Personal(self.root / "private", "demo")
        self.q = "What is the device status?"
        self.row = {
            "subject": "device",
            "field": "status",
            "value": "green",
            "observed": 1,
            "audience": "demo/group",
        }
        self.shared = Findings([self.row], "a" * 64)
        self.resolve = self.enterContext(
            patch("tape.host.project_snapshot", return_value=self.shared)
        )

    def observe(self, value, timestamp):
        self.local.observe(
            "device",
            {"status": value},
            agent="test",
            session_id="demo",
            timestamp=timestamp,
            turn=timestamp,
        )

    def ask(self, q=None):
        return combined_context(self.local, q or self.q, {})

    def test_scope(self):
        self.assertFalse(self.ask("What is my device status?"))
        self.assertFalse(self.ask("What was the device status before?"))
        self.resolve.assert_not_called()
        self.assertFalse(self.ask("What is the device status on branch release?"))
        self.assertIn("green", self.ask())
        self.observe("red", 2)
        self.assertFalse(self.ask("What is the device status on branch release?"))
        both = json.loads(self.ask().split("\n")[1])
        self.assertEqual(both["private"]["source"]["turn"], 2)
        self.assertEqual(both["project"]["source"]["turn"], 0)
        self.assertEqual(both["private"]["value"], "red")
        self.assertEqual(both["project"]["value"], "green")
        self.observe("green", 3)
        self.assertEqual(self.ask().count("green"), 1)
        self.observe("blue", 3)
        self.assertFalse(self.ask())

    def test_ambiguous_or_withdrawn(self):
        self.observe("red", 2)
        self.shared.rows.append(self.row.copy())
        self.assertFalse(self.ask())
        self.shared.rows.clear()
        self.assertIn("red", self.ask())
        self.shared.rows.append(self.row)
        self.local.observe(
            "device", {}, agent="test", session_id="demo", turn=4, timestamp=4
        )
        self.assertFalse(self.ask())

    def test_strict_type(self):
        self.row["value"] = 1
        self.observe(True, 2)
        self.assertIn("values differ", self.ask())

    def test_no_private_fallback_for_withdrawn_decision(self):
        profile = {
            "personal": {
                "scope": "demo",
                "root": str(self.root / "private"),
                "statements": True,
            },
            "project": {"repo": str(self.root / "checkout")},
        }
        self.row.update(
            subject="statement.decision.parser",
            field="decision",
            value="We chose Oak for the parser.",
        )
        with session(self.root / "sessions", "writer") as rec:
            for i, text in enumerate(
                [
                    "We chose Pine for the parser.",
                    "We withdrew our decision for the parser.",
                ]
            ):
                self.assertFalse(
                    before_answer(
                        rec, "writer", {"text": text, "timestamp": i}, profile
                    )
                )
            self.assertEqual(len(rec.memory), 2)
        self.assertFalse(self.ask("What did we decide for the parser?"))
        self.resolve.assert_not_called()
