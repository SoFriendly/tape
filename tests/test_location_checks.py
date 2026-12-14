import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import Memory, Personal
from tape.host import before_answer
from tape.location_checks import reminder, target
from tape.recording import Recorder
from tape.statements import extract


class LocationChecks(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = Personal(self.root, "work")
        self.q = "Please run this on the dock"
        self.locations = ["dock"]
        self.placement = "I put the blue tablet on the dock."

    def observe(self, text, stamp):
        self.p.observe(
            *extract(text, self.locations),
            agent="helper",
            session_id="local",
            turn=stamp,
            timestamp=stamp,
        )

    def note(self, now):
        return reminder(self.p, self.q, self.locations, 60, now=now)

    def test_stale_tied_and_correction(self):
        self.assertFalse(self.note(1))
        self.observe(self.placement, 10)
        self.assertFalse(self.note(9))
        self.assertFalse(self.note(70))
        note = self.note(71)
        self.assertNotIn("tablet", note)
        info = json.loads(note[note.index("{") :])
        self.assertEqual(info["reason"], "stale")
        self.assertEqual(info["source"]["turn"], 10)
        self.observe("I unplugged the dock.", 72)
        self.assertIn("unresolved", self.note(73))
        self.observe(self.placement, 74)
        self.assertFalse(self.note(75))
        self.observe("A reader is on the dock.", 74)
        self.assertFalse(self.note(180))
        self.assertFalse(
            reminder(Personal(self.root, "home"), self.q, self.locations, 60, now=200)
        )

    def test_direct_requests_only(self):
        for q in [
            "Flash it via dock",
            "Deploy it on the dock",
            "Start the game on dock",
            "Send this to the dock",
            "Launch it on dock",
            "Can you run a check through the dock?",
        ]:
            self.assertIsNone(extract(q, self.locations), q)
            self.assertEqual(target(q, self.locations), "statement.occupant.dock", q)
        for q in [
            "Do not flash via dock",
            "What is on the dock?",
            "How do I run this on dock?",
            "Run this on dock or desk",
            "Run this on dock and desk",
            "I can flash via dock",
            "If available, run this on dock",
            "Run this on dock tomorrow",
            "I put the board on dock. Flash it via dock",
            "Run this on dock two",
            "Run this on dock-2",
            "Run this on dock. Never mind",
            "Write a report. Flash on dock",
            "Flash token on dock",
        ]:
            self.assertIsNone(target(q, ["dock", "desk"]), q)

    def test_hermes_profile(self):
        profile = {
            "personal": {
                "root": str(self.root),
                "scope": "work",
                "statements": True,
                "locations": self.locations,
            }
        }
        with Memory(self.root / "chat.cart") as m:

            def call(text, stamp):
                return before_answer(
                    Recorder(m), "session", {"text": text, "timestamp": stamp}, profile
                )

            self.assertFalse(call(self.placement, 1))
            self.assertFalse(call(self.q, 90))
            profile["personal"]["location_max_age_seconds"] = 60
            self.assertIn("stale", call(self.q, 91))
            self.assertFalse(call(self.q, 91.5))
            self.assertFalse(call(self.placement, 92))
            self.assertFalse(call(self.q, 93))
            self.assertEqual(len(m), 6)
