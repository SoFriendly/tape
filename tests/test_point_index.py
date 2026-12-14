import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from tape.grid_journal import GridJournal
from tape.grid_stream import GridFollower
from tape.shared import GridServer


class PointTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "game"
        self.rows = [({"hp": 0}, []), ({"hp": 1}, [])]
        self.frames = np.zeros((2, 64, 64), np.uint8)
        self.frames[1, 3, 2] = 255
        self.pos = np.full((2, 1, 1, 2), -2, np.int32)

    def test_extend(self):
        with (
            GridJournal(self.path, (64, 64), codec="observed-zstd") as g,
            GridFollower(self.path) as f,
        ):
            g.append(self.rows, self.frames, self.pos)
            size = f.warm_points()
            self.assertEqual(size, f.warm_points())
            self.pos[:] = 100
            g.append(self.rows, self.frames, self.pos)
            self.assertEqual(f.observed_at(102, 103, 3), (3, 255))
            self.assertGreater(f.warm_points(), size)
            count = f.decoded_frames
            for t, o in enumerate((-2, -2, 100, 100)):
                self.assertEqual(f.observed_at(o + 2, o + 3, t), (t, 255 * (t % 2)))
                self.assertEqual(f.reports_at(o + 63, o, t), {(0, 0): 0})
                self.assertIsNone(f.observed_at(o + 64, o, t))
            self.assertEqual(count, f.decoded_frames)
            with self.assertRaises(IndexError):
                f.observed_at(0, 1, -1)
            self.assertEqual(f.last_seen(0, 1), (1, 255))
            f.clear_points()
            self.assertEqual(f.observed_at(102, 103, 3), (3, 255))

    def test_dense_and_budget(self):
        with GridJournal(
            self.path,
            (64, 64),
            codec="terrain-zstd",
            terrain=np.zeros((128, 128), np.uint8),
        ) as g:
            g.append(self.rows, self.frames, self.pos)
            self.frames[:] = 63
            g.append(self.rows, self.frames, self.pos)
            f = g.grid
            with self.assertRaises(ValueError):
                f.warm_points(max_bytes=0)
            with self.assertRaises(MemoryError):
                f.warm_points(max_bytes=4096)
            self.assertIsNone(f._points)
            f.warm_points()
            self.assertEqual(f.observed_at(-2, -2, 2), (2, 63))
            self.assertEqual(f.observed_at(0, 1, 1), (1, 255))
            self.assertEqual(f.observed_at(-2, -2, 0), (0, 0))

    def test_permissions(self):
        with GridJournal(self.path, (64, 128), (1, 2), codec="observed-motion") as g:
            g.append(
                self.rows,
                np.concatenate([self.frames, self.frames + 5], axis=2),
                self.pos.repeat(2, axis=2),
            )
        with GridFollower(self.path) as f:
            f.warm_points()
            self.assertEqual(f.reports_at(0, 1, 1), {(0, 0): 255, (0, 1): 4})
            with GridServer(
                f,
                {"client": {"token": "A" * 32, "mode": "read", "views": [[0, 1]]}},
            ) as api:
                self.assertEqual(
                    api.observe("client", x=0, y=1, turn=1)["observation"]["reports"],
                    [{"row": 0, "column": 1, "label": 4}],
                )

    def test_corrupt_second_block(self):
        with GridJournal(self.path, (64, 64), codec="observed-zstd") as g:
            for _ in range(2):
                g.append(self.rows, self.frames, self.pos)
            with g.db:
                g.db.execute(
                    "UPDATE grid_blocks SET checksum=zeroblob(32) WHERE start=2"
                )
        with GridFollower(self.path) as f:
            with self.assertRaises(OSError):
                f.warm_points()
            self.assertIsNone(f._points)
