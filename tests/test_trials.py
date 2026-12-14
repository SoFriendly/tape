import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape.personal import Personal
from tape.trials import Trial


class TestTrial(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.personal = Personal(self.root / "history", "project")
        self.folder = self.root / "work"
        self.folder.mkdir()
        self.path = self.folder / "input"
        self.path.write_text("private-data")
        self.command = [
            sys.executable,
            "-c",
            "from pathlib import Path; exit(0 if Path('override').exists() else 3)",
        ]
        self.trial = Trial(
            self.personal, "runner", self.command, ["input"], self.folder
        )

    def test_retry_conflict_and_corrections(self):
        notes = []
        self.assertEqual(self.trial.run(notes.append), 3)
        self.assertFalse(notes)
        hit = self.trial.prior_failure()
        self.assertEqual(hit["state"]["exit_code"], 3)
        self.assertNotIn("private-data", str(hit))
        self.path.write_text("updated")
        self.assertIsNone(self.trial.prior_failure())
        self.path.write_text("private-data")
        self.assertEqual(self.trial.run(notes.append), 3)
        self.assertEqual(notes, [hit])
        (self.folder / "override").touch()
        self.assertEqual(self.trial.run(notes.append), 0)
        self.assertIsNone(self.trial.prior_failure())
        (self.folder / "override").unlink()
        self.assertEqual(self.trial.run(self.fail), 3)
        self.assertIsNone(self.trial.prior_failure())

    def test_scope(self):
        self.trial.run(self.fail)
        for personal, check, command in [
            (Personal(self.root / "history", "other"), "runner", self.command),
            (self.personal, "other", self.command),
            (self.personal, "runner", [*self.command, "extra"]),
        ]:
            self.assertIsNone(
                Trial(personal, check, command, ["input"], self.folder).prior_failure()
            )

    def test_mutation_and_unsafe_inputs(self):
        command = [
            sys.executable,
            "-c",
            "from pathlib import Path; Path('input').write_text('changed'); exit(4)",
        ]
        trial = Trial(self.personal, "runner", command, ["input"], self.folder)
        self.assertEqual(trial.run(self.fail), 4)
        self.path.write_text("private-data")
        self.assertIsNone(trial.prior_failure())
        (self.folder / "link").symlink_to(self.path)
        for files in [["link"], ["../work/input"], [str(self.path)], [], ["."]]:
            with self.assertRaises(ValueError):
                Trial(
                    self.personal, "runner", command, files, self.folder
                ).prior_failure()

    def test_preflight_is_read_only_for_candidates(self):
        from tape.trials import prior_failures

        marker = self.folder / "unexpected"
        control = Trial(
            self.personal,
            "other",
            [sys.executable, "-c", "open('unexpected','w').close()"],
            ["input"],
            self.folder,
        )
        batch = {"a": self.trial, "b": control}
        self.assertEqual(prior_failures(batch), {})
        self.trial.run(self.fail)
        notes = prior_failures(batch)
        self.assertEqual(notes, {"a": self.trial.prior_failure()})
        self.assertFalse(marker.exists())
        with self.assertRaises(ValueError):
            prior_failures({"bad\nlabel": control})
        with self.assertRaises(ValueError):
            prior_failures({str(i): control for i in range(33)})

    def test_stable_advisory_order(self):
        from tape.trials import trial_order

        alternate = Trial(
            self.personal, "alternate", self.command, ["input"], self.folder
        )
        batch = {"older": self.trial, "new": alternate}
        self.trial.run(self.fail)
        order, notes = trial_order(batch)
        self.assertEqual(order, ["new", "older"])
        self.assertEqual(list(notes), ["older"])
        self.assertEqual(list(batch), ["older", "new"])
        alternate.run(self.fail)
        self.assertEqual(trial_order(batch)[0], list(batch))
