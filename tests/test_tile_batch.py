import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from tape.grid_journal import GridJournal, GridSnapshot
from tape.grid_stream import GridFollower
from tape.vt_native import LiveEncoder


class TileBatchTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "map"

    def game(self):
        return GridJournal(self.path, (64, 64), codec="observed-motion")

    def data(self, n):
        frames = np.random.default_rng(734).integers(0, 256, (n, 64, 64), np.uint8)
        origins = np.zeros((n, 1, 1, 2), np.int32)
        origins[:, 0, 0, 0] = np.arange(n) * 256 - 512
        return [({"turn": i}, []) for i in range(n)], frames, origins

    def test_two_batches_and_independent_seek(self):
        rows, frames, origins = self.data(35)
        with self.game() as game:
            game.append(rows, frames, origins)
            self.assertEqual(game.grid._terrain.encoder.batches, 2)
        with patch("tape.observed_map.CACHE", 1), GridSnapshot(self.path) as snap:
            for t in (34, 0, 31, 32, 7, 1):
                self.assertEqual(snap.recall(t)[0], rows[t][0])
                np.testing.assert_array_equal(snap.grid.recall(t), frames[t])
            self.assertEqual(len(snap.grid._terrain.tiles), 1)
            for t in reversed(range(35)):
                tile, _ = snap.grid._terrain._tile((t - 2, 0), False)
                np.testing.assert_array_equal(tile[:64, :64], frames[t])

    def test_repaired_and_updated_tiles(self):
        rows, frames, origins = self.data(4)
        with self.game() as game:
            game.grid._terrain.encoder = LiveEncoder(256, 256, quality=15)
            game.append(rows, frames, origins)
            origins[:, :, :, 1] = 64
            game.append(rows, frames ^ 255, origins)
            self.assertEqual(game.grid._terrain.encoder.batches, 2)
            self.assertGreater(
                game.db.execute(
                    "SELECT sum(length(side)) FROM observed_tiles"
                ).fetchone()[0],
                0,
            )
        with GridFollower(self.path) as reader:
            for i in range(4):
                np.testing.assert_array_equal(reader.recall(i), frames[i])
                np.testing.assert_array_equal(reader.recall(i + 4), frames[i] ^ 255)

    def test_partial_tile_insert_rolls_back(self):
        rows, frames, origins = self.data(4)
        with self.game() as game:
            game.db.execute("""CREATE TEMP TRIGGER fail BEFORE INSERT ON observed_tiles
                              WHEN new.x=0 BEGIN SELECT RAISE(ABORT,'fail'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                game.append(rows, frames, origins)
            self.assertEqual(len(game), 0)
            self.assertFalse(game.grid._terrain.tiles)
            self.assertEqual(
                game.db.execute("SELECT count(*) FROM observed_tiles").fetchone()[0], 0
            )
            game.db.execute("DROP TRIGGER fail")
            game.append(rows, frames ^ 255, origins)
        with GridFollower(self.path) as reader:
            for i in range(4):
                np.testing.assert_array_equal(reader.recall(i), frames[i] ^ 255)

    def test_shape_and_closed_handle(self):
        enc = LiveEncoder(256, 256)
        try:
            for a in (
                np.zeros((0, 256, 256), np.uint8),
                np.zeros((33, 256, 256), np.uint8),
                np.zeros((2, 256, 256), np.int32),
                np.zeros((1, 64, 64), np.uint8),
            ):
                with self.assertRaises(ValueError):
                    enc.encode_tiles(a)
        finally:
            enc.close()
        with self.assertRaises(RuntimeError):
            enc.encode_tiles(np.zeros((1, 256, 256), np.uint8))
