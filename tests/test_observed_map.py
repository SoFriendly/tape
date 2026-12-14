import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from tape.grid_journal import GridJournal
from tape.grid_stream import GridFollower
from tape.shared import GridServer


class ObservedMapTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "campaign"
        self.rows = [({"hp": i}, []) for i in range(3)]
        self.frames = np.zeros((3, 64, 128), np.uint8)
        self.frames[:, :, 64:] = 193
        self.frames[1, :, 0:64] = 87
        self.pos = np.zeros((3, 1, 2, 2), np.int32)

    def game(self, codec="observed-zstd"):
        return GridJournal(self.path, (64, 128), (1, 2), codec=codec)

    def test_growth_reopen_visibility(self):
        with self.game("observed-motion") as game, GridFollower(self.path) as f:
            self.pos[1, :, 0, 0] = 15
            self.pos[2, :, :, 0] = 100
            game.append(self.rows, self.frames, self.pos)
            self.assertEqual(f.reports_at(16, 1, 0), {(0, 0): 0, (0, 1): 193})
            self.assertEqual(f.reports_at(16, 1, 1), {(0, 0): 87, (0, 1): 193})
            self.assertIsNone(f.last_reports(90, 1))
            with GridServer(
                f, {"client": {"token": "A" * 32, "mode": "read", "views": [[0, 1]]}}
            ) as api:
                self.assertIsNone(
                    api.observe("client", x=74, y=1, turn=1)["observation"]
                )
                self.assertEqual(
                    api.observe("client", x=16, y=1, turn=0)["observation"]["reports"],
                    [{"row": 0, "column": 1, "label": 193}],
                )
            self.pos[:] = 80
            game.append(self.rows, self.frames, self.pos)
            self.assertEqual(f.reports_at(90, 90, 3), {(0, 0): 0, (0, 1): 193})
            self.assertIsNone(f.last_reports(90, 90, at_or_before=2))
            self.assertEqual(f.reports_at(16, 1, 0), {(0, 0): 0, (0, 1): 193})
            self.assertGreater(game.grid._terrain.encoder.batches, 1)
        with self.game("observed-motion") as reopened:
            for t in range(6):
                np.testing.assert_array_equal(
                    reopened.grid.recall(t), self.frames[t % 3]
                )
            self.assertEqual(reopened.grid._terrain.tiles[0, 0][0][1, 16], 0)

    def test_read_after_eviction(self):
        rng = np.random.default_rng(13)
        frames = rng.integers(0, 256, self.frames.shape, dtype=np.uint8)
        self.pos[0] = (-31, -59)
        self.pos[1, 0] = [(-(2**31), -(2**31)), (2**31 - 1, 2**31 - 1)]
        self.pos[2] = (253, 252)
        with patch("tape.observed_map.CACHE", 1), self.game() as game:
            game.append(self.rows, frames, self.pos)
            game.append(self.rows, frames, self.pos)
            with GridFollower(self.path) as f:
                for t in (5, 0, 3, 1, 4, 2):
                    np.testing.assert_array_equal(f.recall(t), frames[t % 3])
                    self.assertEqual(len(f._terrain.tiles), 1)

    def test_rollback(self):
        with self.game() as game:
            game.db.execute(
                "CREATE TEMP TRIGGER fail BEFORE INSERT ON payload BEGIN SELECT RAISE(ABORT,'fail'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                game.append(self.rows, self.frames, self.pos)
            self.assertEqual(
                game.db.execute("SELECT count(*) FROM observed_tiles").fetchone()[0], 0
            )
            self.assertFalse(game.grid._terrain.tiles)
            game.db.execute("DROP TRIGGER fail")
            game.append(self.rows, self.frames ^ 255, self.pos)
            self.assertEqual(game.grid._terrain.tiles[0, 0][0][0, 0], 255)
            game.db.execute("UPDATE observed_tiles SET mask=zeroblob(3)")
            game.db.commit()
        with GridFollower(self.path) as f, self.assertRaises(OSError):
            f.recall(0)

    def test_conflicting_settings(self):
        with self.game():
            pass
        with self.assertRaises(ValueError):
            self.game("motion")
