from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import Personal
from tape.changes import check_subject


class TestObservedChanges(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.memory = Personal(tmp.name, "demo")

    def put(self, turn, value, stamp=None, *, subject="delivery", fields=("window",)):
        return self.memory.observe_change(
            subject,
            {"window": value, "internal": turn},
            fields=fields,
            agent="tester",
            session_id="demo",
            turn=turn,
            timestamp=stamp if stamp is not None else turn,
        )

    def test_only_changes(self):
        self.assertIsNone(self.put(0, "morning"))
        self.assertIsNone(self.put(1, "morning"))
        self.assertIsNone(self.put(2, "unrelated", subject="other"))
        result = self.put(3, "evening")
        self.assertEqual(
            result["changes"], {"window": {"before": "morning", "after": "evening"}}
        )
        self.assertEqual(result["before"]["turn"], 1)
        self.assertEqual(result["after"]["turn"], 3)
        self.assertIsNone(self.put(3, "evening"))
        with self.assertRaises(ValueError):
            self.put(3, "noon")
        self.assertIsNone(self.put(4, "noon", stamp=1.5))
        self.assertIsNone(self.put(5, "evening"))

    def test_ambiguity_and_missing_fields(self):
        self.assertIsNone(self.put(0, False))
        self.assertIsNone(self.put(1, 0, stamp=0))
        self.assertIsNone(self.put(2, 1))
        self.assertIsNotNone(self.put(3, True))
        self.assertIsNone(self.put(4, None, fields=("unreported",)))
        with self.assertRaises(ValueError):
            self.put(5, "x", fields="window")

    def test_raw_commands(self):
        cmd = "python -B -m unittest test_sample"
        k = check_subject(cmd, "/repo", "unittest")
        self.assertNotIn("sample", k)
        self.assertNotEqual(k, check_subject(cmd, "/other", "unittest"))
        self.assertNotEqual(k, check_subject(cmd, "/repo", "unittest", login=False))
        for invalid in (
            "cd /x && " + cmd,
            "echo " + cmd,
            cmd + " | tail",
            cmd + "; pwd",
            cmd + "\nls",
            cmd + " $(pwd)",
        ):
            self.assertIsNone(check_subject(invalid, "/repo", "unittest"))
