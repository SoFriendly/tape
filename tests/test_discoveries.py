import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from tape.grid_journal import GridJournal, GridSnapshot
from tape.grid_stream import GridFollower
from tape.observed_map import DISCOVERY_CODECS


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "map"
        self.origins = np.zeros((1, 1, 1, 2), np.int32)
        self.frames = np.zeros((1, 64, 64), np.uint8)
        self.rows = [({"hp": 2}, [])]

    def game(self):
        return GridJournal(self.path, (64, 64), codec="discoveries-zstd")

    def test_overlap_zero_and_reopen(self):
        for codec in DISCOVERY_CODECS:
            path = self.path.with_name(codec)
            frames = np.zeros((3, 64, 128), np.uint8)
            frames[:, :, 64:] = 253
            frames[1, :, :64] = 81
            origins = np.full((3, 1, 2, 2), -24, np.int32)
            origins[2, :, :, :] = 200
            with (
                GridJournal(path, (64, 128), (1, 2), codec=codec) as g,
                GridFollower(path) as f,
            ):
                g.append(self.rows * 2, frames[:2], origins[:2])
                f.warm_points()
                self.assertEqual(f.reports_at(1, 1, 0), {(0, 0): 0, (0, 1): 253})
                self.assertEqual(f.reports_at(1, 1, 1), {(0, 0): 81, (0, 1): 253})
                self.assertEqual(g.grid._terrain.tiles[0, 0][0][1, 1], 0)
                with GridSnapshot(path) as snap:
                    g.append(self.rows, frames[2:], origins[2:])
                    self.assertEqual(len(snap.grid), 2)
                    f.warm_points()
                    self.assertEqual(
                        f.reports_at(260, 260, 2), {(0, 0): 0, (0, 1): 253}
                    )
                    self.assertEqual(f.reports_at(1, 1, 2), {})
                g.append(self.rows, frames[1:2] ^ 7, origins[1:2])
                self.assertEqual(
                    g.db.execute("SELECT count(*) FROM discoveries").fetchone()[0], 2
                )
            with GridSnapshot(path) as snap:
                for t in (2, 0, 1, 3):
                    np.testing.assert_array_equal(
                        snap.grid.recall(t), frames[t] if t < 3 else frames[1] ^ 7
                    )

    def test_one_cell_and_eviction(self):
        rng = np.random.default_rng(43)
        frames = rng.integers(0, 256, (6, 64, 64), np.uint8)
        pos = np.array(
            [[0, 0], [1, 0], [0, 1], [1, 1], [255, -1], [1, 1]], np.int32
        ).reshape(6, 1, 1, 2)
        with (
            patch("tape.observed_map.CACHE", 1),
            patch("tape.discoveries.PAGE_CACHE", 1),
        ):
            with self.game() as g:
                for i in range(len(frames)):
                    g.append(self.rows, frames[i : i + 1], pos[i : i + 1])
                pages = g.db.execute(
                    "SELECT page FROM observed_tiles WHERE x=0 AND y=0 ORDER BY page"
                )
                self.assertEqual(
                    [len(g.grid._terrain._page(page)[0, 0][1]) for (page,) in pages],
                    [4096, 64, 64, 1, 63],
                )
            with GridFollower(self.path) as f:
                for i in (5, 4, 2, 0, 1, 3):
                    np.testing.assert_array_equal(f.recall(i), frames[i])
                    self.assertEqual(len(f._terrain.pages), 1)

    def test_large_group(self):
        rng = np.random.default_rng(21)
        frame = rng.integers(0, 256, (1, 768, 768), np.uint8)
        with GridJournal(self.path, (768, 768), codec="discoveries-motion") as g:
            g.append(self.rows, frame, self.origins)
            self.assertEqual(
                g.db.execute("SELECT n FROM discoveries ORDER BY id").fetchall(),
                [(64,), (8,)],
            )
        with GridFollower(self.path) as f:
            np.testing.assert_array_equal(f.recall(0), frame[0])

    def test_rollback_and_corruption(self):
        with self.game() as g:
            g.db.execute(
                "CREATE TEMP TRIGGER fail BEFORE INSERT ON grid_blocks BEGIN SELECT RAISE(ABORT,'failed'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                g.append(self.rows, self.frames, self.origins)
            self.assertFalse(g.grid._terrain.changes)
            self.assertFalse(g.grid._terrain.pages)
            self.assertEqual(
                g.db.execute("SELECT count(*) FROM discoveries").fetchone()[0], 0
            )
            g.db.execute("DROP TRIGGER fail")
            g.append(self.rows, self.frames, self.origins)
            g.db.execute("UPDATE discoveries SET digest=zeroblob(32)")
            g.db.commit()
        with GridFollower(self.path) as f, self.assertRaises(OSError):
            f.recall(0)

    def test_missing_zero_coverage(self):
        with self.game() as g:
            g.append(self.rows, self.frames, self.origins)
            g.append(self.rows, self.frames, self.origins + 1)
            g.db.execute("DELETE FROM observed_tiles WHERE page=1")
            g.db.commit()
        with GridFollower(self.path) as f, self.assertRaises(OSError):
            f.recall(0)
