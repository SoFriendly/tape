import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from tape.grid_journal import GridJournal
from tape.grid_stream import GridFollower, GridStream
from tape.terrain import predict


class TerrainTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "journal"
        self.base = np.random.default_rng(63).integers(
            0, 256, size=(128, 192), dtype=np.uint8
        )

    def test_projection_and_clipping(self):
        origins = np.array([[[[0, 0], [160, 0]], [[17, 33], [12, 96]]]], dtype=np.int32)
        for coords in (origins, origins - 4, origins + 50, origins - 2**30):
            projected = predict(self.base, (64, 64), coords)
            for y, x in np.ndindex(64, 64):
                ox, oy = coords[0, y // 32, x // 32]
                u, v = int(ox) + x % 32, int(oy) + y % 32
                expected = self.base[v, u] if 0 <= u < 192 and 0 <= v < 128 else 0
                self.assertEqual(projected[0, y, x], expected)

    def test_multi_view(self):
        rows = [({"hp": i}, []) for i in range(4)]
        origins = np.zeros((4, 1, 2, 2), np.int32)
        origins[:, 0, 1, 0] = 1
        frames = predict(self.base, (64, 128), origins)
        frames[1, 9, 3] = 27
        frames[1, 9, 66] = 28
        with GridJournal(
            self.path, (64, 128), (1, 2), codec="terrain-motion", terrain=self.base
        ) as game:
            self.base[:] = 0
            game.append(rows, frames, origins)
            with GridFollower(self.path) as reader:
                self.assertEqual(reader.reports_at(3, 9, 1), {(0, 0): 27, (0, 1): 28})
                self.assertIsNone(reader.last_reports(70, 2))
                game.append(rows, frames, origins)
                self.assertEqual(
                    reader.last_reports(3, 9, at_or_before=5),
                    (5, {(0, 0): 27, (0, 1): 28}),
                )
        with GridJournal(self.path, (64, 128), (1, 2), codec="terrain-motion") as game:
            for t in range(8):
                np.testing.assert_array_equal(game.grid.recall(t), frames[t % 4])
            self.assertEqual(
                game.db.execute(
                    "SELECT count(*) FROM payload WHERE typeof(video)='integer'"
                ).fetchone()[0],
                1,
            )
            self.assertGreater(
                game.db.execute("SELECT length(video) FROM terrain").fetchone()[0], 0
            )

    def test_seek_units_share_one_commit(self):
        terrain = np.zeros((512, 512), np.uint8)
        frames = np.broadcast_to(
            np.arange(9, dtype=np.uint8)[:, None, None], (9, 512, 512)
        )
        positions = np.zeros((9, 1, 1, 2), int)
        rows = [({"turn": t}, []) for t in range(9)]
        with (
            GridJournal(
                self.path, (512, 512), codec="terrain-zstd", terrain=terrain
            ) as game,
            GridFollower(self.path) as reader,
        ):
            game.db.execute(
                "CREATE TEMP TRIGGER fail BEFORE INSERT ON payload WHEN NEW.start=8 BEGIN SELECT RAISE(ABORT,'failure'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                game.append(rows, frames, positions)
            self.assertEqual(len(reader), 0)
            self.assertEqual(len(game), 0)
            game.db.execute("DROP TRIGGER fail")
            game.append(rows, frames, positions)
            self.assertEqual(reader.observed_at(42, 50, 7), (7, 7))
            self.assertEqual(reader.decoded_frames, 4)
            self.assertEqual(reader.observed_at(42, 50, 8), (8, 8))
            self.assertEqual(reader.decoded_frames, 5)
            self.assertEqual(game.recall(8)[0], {"turn": 8})

    def test_invalid_reference(self):
        for data in (None, self.base.astype(float), self.base[:48]):
            with self.assertRaises(ValueError):
                GridJournal(self.path, (64, 64), codec="terrain-zstd", terrain=data)
        with self.assertRaises(ValueError):
            GridStream(self.path, (64, 64), (1, 1), codec="terrain-motion")
        with GridJournal(
            self.path, (64, 64), codec="terrain-zstd", terrain=self.base
        ) as game:
            game.append(
                [({}, [])], self.base[None, :64, :64], np.zeros((1, 1, 1, 2), int)
            )
        with self.assertRaises(ValueError):
            GridJournal(
                self.path, (64, 64), codec="terrain-zstd", terrain=self.base ^ 1
            )
        with GridJournal(self.path, (64, 64), codec="terrain-zstd") as game:
            game.db.execute("UPDATE terrain SET checksum=zeroblob(32)")
            game.db.commit()
        with self.assertRaises(OSError):
            GridFollower(self.path)
