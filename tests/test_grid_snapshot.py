import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from tape.grid_journal import GridJournal, GridSnapshot
from tape.journal import JournalReader
from tape.sightings import event_context


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "game ?#1"

    def test_commit_during_selection(self):
        with GridJournal(self.path, (64, 64), codec="observed-zstd") as writer:

            def commit(i):
                row = (
                    {"hp": i},
                    [{"action": "look", "player": f"look #{i}", "succeeded": True}],
                )
                writer.append(
                    [row],
                    np.full((1, 64, 64), i, np.uint8),
                    np.zeros((1, 1, 1, 2), np.int32),
                )

            def select(*args, **kwargs):
                commit(2)
                return "event_context", {"action": "look"}, 0

            commit(1)
            with GridSnapshot(self.path) as snap:
                reader = JournalReader(snap, ["look"])
                result = event_context(
                    reader,
                    snap.grid,
                    "Quote my last look command.",
                    3,
                    9,
                    choose=select,
                )
                self.assertEqual(result["record"]["player_text"], "look #1")
                self.assertEqual(result["record"]["state"], {"hp": 1})
                self.assertEqual(
                    result["record"]["observation"], {"turn": 0, "label": 1}
                )
                self.assertEqual(len(snap.grid), 1)
                with self.assertRaises(IndexError):
                    snap.recall(1)
                with self.assertRaises(TypeError):
                    snap.record({}, [])
                with self.assertRaises(sqlite3.OperationalError):
                    snap.db.execute("DELETE FROM campaign")
                with GridSnapshot(self.path) as current:
                    self.assertEqual(len(current), 2)
                    self.assertEqual(current.recall(1)[0], {"hp": 2})
                    self.assertEqual(current.grid.observed_at(3, 9, 1), (1, 2))
                self.assertEqual(len(snap.grid), 1)

    def test_missing_or_wrong_file(self):
        with self.assertRaises(sqlite3.OperationalError):
            GridSnapshot(self.path)
        self.assertFalse(self.path.exists())
        self.path.touch()
        with self.assertRaises(ValueError):
            GridSnapshot(self.path)
        self.assertEqual(self.path.stat().st_size, 0)
