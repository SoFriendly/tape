import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import Personal
from tape.location_checks import reminder
from tape.peer import page, pull
from tape.statements import extract


class Preflight(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = Personal(self.root, "campaign")
        self.q = "quest 7 key count"
        self.write(1, 4)
        self.saved = self.p.evidence(self.q)

    def write(self, stamp, value, agent="gm"):
        self.p.observe(
            "quest_7",
            {"key_count": value} if value is not None else {},
            agent=agent,
            session_id="session",
            turn=stamp,
            timestamp=stamp,
        )

    def test_age_and_changes(self):
        def status(now):
            return self.p.recheck(self.saved, max_age_seconds=20, now=now)["status"]

        self.assertEqual(status(0), "clock_conflict")
        self.assertEqual(status(21), "same_report")
        self.assertEqual(status(22), "stale")
        self.write(3, 4)
        self.write(2, 2)
        self.assertEqual(status(4), "superseded")
        self.write(5, None)
        self.assertEqual(status(6), "field_missing")
        self.write(5, 8, "other")
        self.assertEqual(status(7), "unknown")

    def test_receiver(self):
        peer = Personal(self.root / "peer", "campaign")
        peer.observe(
            "quest_8",
            {"key_count": 2},
            agent="player",
            session_id="reader",
            turn=10,
            timestamp=4,
        )

        def check():
            return peer.recheck(self.saved, max_age_seconds=60, now=5)

        self.assertEqual(check(), {"status": "unknown"})

        def sync():
            pull(peer, "source", lambda offset, anchor: page(self.p, offset, anchor))

        sync()
        self.assertEqual(
            check(),
            {"status": "same_report", "observation": 1, "source": self.saved["source"]},
        )
        self.write(3, 99)
        sync()
        result = check()
        self.assertEqual(result["status"], "superseded")
        self.assertEqual(result["source"]["turn"], 3)
        self.assertNotIn("value", result)

    def test_scope_and_types(self):
        for change in [{"value": 4.0}, {"field": "other"}, {"subject": "quest_8"}]:
            self.assertEqual(
                self.p.recheck({**self.saved, **change}, max_age_seconds=8, now=3),
                {"status": "unknown"},
            )
        with self.assertRaises(ValueError):
            Personal(self.root, "other").recheck(self.saved, max_age_seconds=10)
        for age in [float("inf"), float("nan"), -1, 0, True]:
            with self.assertRaises(ValueError):
                self.p.recheck(self.saved, max_age_seconds=age)

    def test_cli(self):
        self.p.observe(
            "parcel",
            {"status": "pending"},
            agent="shop",
            session_id="order",
            turn=1,
            timestamp=time.time(),
        )
        hit = self.p.evidence("parcel status")
        result = subprocess.check_output(
            [
                sys.executable,
                "-I",
                "-m",
                "tape.peer",
                "recheck",
                "--scope",
                "campaign",
                "--root",
                str(self.root),
                "--max-age-seconds",
                "60",
            ],
            input=json.dumps(hit).encode(),
        )
        self.assertEqual(json.loads(result)["status"], "same_report")

    def test_repeated_delivery(self):
        def place(stamp):
            self.p.observe(
                *extract("Blue tablet on dock.", ["dock"]),
                agent="operator",
                session_id="owner",
                timestamp=stamp,
                turn=stamp,
            )

        def ask(sid):
            return reminder(
                self.p, "Run this via dock", ["dock"], 5, now=50, consumer=("test", sid)
            )

        place(1)
        with ThreadPoolExecutor(max_workers=4) as workers:
            self.assertEqual(sum(map(bool, workers.map(ask, ["reader"] * 8))), 1)
        self.assertTrue(ask("second"))
        place(3)
        self.assertTrue(ask("reader"))
        self.assertFalse(ask("reader"))
        self.assertEqual(len(page(self.p, 0, None)["rows"]), 3)
        cache = (self.p.root / "location-notices.sqlite3").read_bytes()
        for token in (b"tablet", b"reader", b"dock", b"operator"):
            self.assertNotIn(token, cache)
