import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import Personal
from tape.peer import page, pull, ssh_pull


class TestPeer(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a = Personal(self.root / "a", "home")
        self.b = Personal(self.root / "b", "home")

    def add(self, personal, stamp, value, session="source"):
        personal.observe(
            "parcel",
            {"status": value},
            agent="sender",
            session_id=session,
            turn=stamp,
            timestamp=stamp,
        )

    def fetch(self, offset, anchor):
        return page(self.a, offset, anchor)

    def test_resume_and_reverse(self):
        for i in range(67):
            self.add(self.a, i, i)

        def interrupted(offset, anchor):
            if offset:
                raise TimeoutError
            return self.fetch(offset, anchor)

        with self.assertRaises(TimeoutError):
            pull(self.b, "a", interrupted)
        self.assertEqual(self.b.evidence("parcel status")["value"], 63)
        self.assertEqual(
            pull(self.b, "a", self.fetch), {"cursor": 67, "received": 3, "added": 3}
        )
        self.assertEqual(pull(self.b, "a", self.fetch)["received"], 0)
        self.assertEqual(pull(self.b, "other alias", self.fetch)["added"], 0)
        self.add(self.b, 99, "corrected", "local")
        self.assertEqual(
            pull(self.a, "b", lambda *args: page(self.b, *args))["added"], 1
        )
        self.assertEqual(pull(self.b, "a", self.fetch)["added"], 0)
        self.assertEqual(self.b.evidence("parcel status")["value"], "corrected")
        self.assertEqual(self.a.evidence("parcel status", at=66)["value"], 66)

    def test_conflict_preflight(self):
        self.add(self.a, 1, "early")
        self.add(self.a, 2, "mine")
        self.add(self.b, 2, "theirs")
        with self.assertRaises(ValueError):
            pull(self.b, "a", self.fetch)
        self.assertIsNone(self.b.evidence("parcel status", at=1))

    def test_wrong_scope_and_reset(self):
        self.add(self.a, 5, "waiting")
        with self.assertRaises(ValueError):
            pull(Personal(self.root / "b", "other"), "a", self.fetch)
        pull(self.b, "a", self.fetch)
        new = Personal(self.root / "c", "home")
        self.add(new, 9, "different")
        with self.assertRaises(ValueError):
            pull(self.b, "a", lambda *args: page(new, *args))
        self.assertEqual(self.b.evidence("parcel status")["value"], "waiting")

    @patch("tape.peer.subprocess.check_output")
    def test_transport(self, command):
        self.add(self.a, 1, "waiting")
        command.return_value = json.dumps(self.fetch(0, None)).encode()
        with self.assertRaises(ValueError):
            ssh_pull(self.b, "-unsafe", "/remote")
        command.assert_not_called()
        ssh_pull(self.b, "studio", "/dir with spaces")
        argv = command.call_args.args[0]
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertTrue(argv[-1].startswith("tape advanced personal emit "))
        self.assertIn("'/dir with spaces'", argv[-1])
        self.assertNotIn("waiting", str(argv))
