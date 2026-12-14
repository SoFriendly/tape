import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from tape.grid_journal import GridJournal, GridSnapshot
from tape.grid_stream import GridFollower
from tape.observed_map import DISCOVERY_CODECS


class DiscoveryCompactionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "game"

    def append(self, g, x, y=0):
        t = len(g)
        frame = np.full((1, 64, 64), t, np.uint8)
        g.append([({"turn": t}, [])], frame, [[[(x, y)]]])

    def test_checkpoint_preserves_first_values_and_history(self):
        for mode in DISCOVERY_CODECS:
            path = self.path.with_name(mode)
            with GridJournal(path, (64, 64), codec=mode) as g:
                for t in range(16):
                    self.append(g, t)
                with GridSnapshot(path) as old:
                    for t in range(16, 33):
                        self.append(g, t)
                    self.assertEqual(len(old), 16)
                    self.assertEqual(old.grid.observed_at(63, 2, 15), (15, 15))
                    self.assertEqual(
                        old.db.execute("SELECT count(*) FROM discoveries").fetchone()[
                            0
                        ],
                        16,
                    )
                self.assertEqual(
                    g.db.execute("SELECT count(*) FROM discoveries").fetchone()[0], 1
                )
            with GridSnapshot(path) as current:
                current.grid.warm_points()
                for t in reversed(range(33)):
                    self.assertEqual(current.grid.observed_at(63, 2, t), (t, t))
                    self.assertTrue((current.grid.recall(t) == t).all())
                tile, mask = current.grid._terrain.tiles[0, 0]
                self.assertEqual(int(mask.sum()), 96 * 64)
                np.testing.assert_array_equal(tile[0, 63:96], np.arange(33))

    def test_hybrid_promotes_full_frame_and_reopens_mixed_history(self):
        with GridJournal(self.path, (64, 64), codec="discoveries-hybrid") as g:
            for t in range(64):
                self.append(g, t)
            self.assertIsNone(g.grid._terrain.encoder)
            self.append(g, 64)
            self.append(g, 65)
            self.assertEqual(g.grid._terrain.encoder.batches, 1)
            self.assertEqual(
                g.db.execute("SELECT n FROM discoveries ORDER BY id").fetchall(),
                [(1,), (-64,)],
            )
            with GridSnapshot(self.path) as snap:
                self.assertTrue((snap.grid.recall(65) == 65).all())
        with GridSnapshot(self.path) as snap:
            for t in reversed(range(66)):
                self.assertTrue((snap.grid.recall(t) == t).all())

    def test_reject_malformed_fragment(self):
        with GridJournal(self.path, (64, 64), codec="discoveries-compact") as g:
            self.append(g, 0)
            for assignment in (
                "n=0",
                "n=-4095",
                "n=-8192",
                "video=x'01'",
                "side=x'00'",
                "digest=zeroblob(32)",
            ):
                g.db.execute("BEGIN")
                try:
                    g.db.execute("UPDATE discoveries SET " + assignment)
                    with self.assertRaises(OSError):
                        g.grid._terrain._page(1)
                finally:
                    g.db.rollback()

    def test_retire_only_after_last_reference(self):
        with (
            patch("tape.discoveries.MAX_TILE_PAGES", 2),
            GridJournal(self.path, (64, 64), codec="discoveries-zstd") as g,
        ):
            self.append(g, 224)
            self.append(g, 223)
            self.append(g, 222)
            self.assertEqual(
                g.db.execute("SELECT count(*) FROM discoveries").fetchone()[0], 2
            )
            with GridFollower(self.path) as f:
                self.assertEqual(f.observed_at(286, 4, 0), (0, 0))
                self.append(g, 225)
                self.append(g, 226)
                self.assertEqual(f.observed_at(289, 4, 4), (4, 4))
                self.assertEqual(f.observed_at(286, 4, 0), (0, 0))
            self.assertIsNone(
                g.db.execute("SELECT id FROM discoveries WHERE id=1").fetchone()
            )
            self.assertEqual(
                g.db.execute("SELECT count(*) FROM discoveries").fetchone()[0], 2
            )

    def test_reader_racing_retirement(self):
        with (
            patch("tape.discoveries.MAX_TILE_PAGES", 2),
            GridJournal(self.path, (64, 64), codec="discoveries-zstd") as g,
            GridFollower(self.path) as f,
        ):
            self.append(g, 0)
            self.append(g, 1)
            original = f._terrain._page

            def during(page):
                if page == 2:
                    self.append(g, 2)
                return original(page)

            with patch.object(f._terrain, "_page", during):
                self.assertEqual(f.observed_at(64, 1, 1), (1, 1))
            self.assertFalse(f.db.in_transaction)
            self.assertEqual(f.observed_at(65, 1, 2), (2, 2))

    def test_abort_and_reopen_legacy(self):
        with GridJournal(self.path, (64, 64), codec="discoveries-zstd") as g:
            for x in range(5):
                self.append(g, x)
        with (
            patch("tape.discoveries.MAX_TILE_PAGES", 2),
            GridJournal(self.path, (64, 64), codec="discoveries-zstd") as g,
        ):
            g.db.execute(
                "CREATE TEMP TRIGGER fail BEFORE INSERT ON grid_blocks BEGIN SELECT RAISE(ABORT,'stop'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                self.append(g, 5)
            self.assertEqual(
                g.db.execute("SELECT count(*) FROM discoveries").fetchone()[0], 5
            )
            g.db.execute("DROP TRIGGER fail")
            self.append(g, 5)
            self.assertEqual(
                g.db.execute("SELECT count(*) FROM discoveries").fetchone()[0], 1
            )
            with GridFollower(self.path) as f:
                for t in range(6):
                    self.assertEqual(f.observed_at(t + 63, 0, t), (t, t))

    def test_merged_masks_respect_page_size(self):
        shape = (128, 9 * 256)
        with (
            patch("tape.discoveries.MAX_TILE_PAGES", 1),
            GridJournal(self.path, shape, codec="discoveries-zstd") as g,
        ):
            for i in range(2):
                g.append(
                    [({"turn": i}, [])],
                    np.full((1, *shape), i, np.uint8),
                    [[[(0, 128 * i)]]],
                )
            self.assertEqual(
                g.db.execute("SELECT n FROM discoveries ORDER BY id").fetchall(),
                [(64,), (8,)],
            )
        with GridSnapshot(self.path) as snap:
            for i in range(2):
                self.assertTrue((snap.grid.recall(i) == i).all())
