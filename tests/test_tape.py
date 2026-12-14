import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from tape import Tape


class TapeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.cart"
        self.tape = Tape()
        self.grid = np.zeros((64, 64), dtype=np.uint8)

    def test_snapshots(self):
        for i in range(3):
            self.grid[0, 0] = i
            self.tape.record(self.grid)
        self.tape.recall(0).fill(5)
        self.assertEqual(self.tape.rewind(2)[0, 0], 0)
        self.assertEqual([x[0, 0] for x in self.tape.replay(1, 3)], [1, 2])
        with self.assertRaises(IndexError):
            self.tape.rewind(3)

    def test_validation(self):
        with self.assertRaises(ValueError):
            self.tape.save(self.path)
        self.tape.record(self.grid)
        for invalid in (self.grid + 6, self.grid - 1, self.grid.astype(float),
                        np.zeros((128, 64), dtype=int), self.grid[0]):
            with self.assertRaises(ValueError):
                self.tape.record(invalid)

    def test_round_trip(self):
        for i in range(12):
            self.grid[20, i] = 2
            self.tape.record(self.grid)
        self.tape.save(self.path, keyframe_interval=4)
        restored = Tape.load(self.path)
        self.assertEqual(len(restored), 12)
        for i in range(12):
            np.testing.assert_array_equal(restored.recall(i), self.tape.recall(i))
        with patch("tape._decode", return_value=np.zeros((12, 64, 64), dtype=np.uint8)):
            with self.assertRaisesRegex(ValueError, "verification"):
                Tape.load(self.path)

    def test_refuse_lossy_save(self):
        self.path.write_bytes(b"original")
        self.tape.record(self.grid)
        with patch("tape.vt_encode_y10", return_value=b"mock"), patch(
            "tape._decode", return_value=[self.grid + 1]
        ):
            with self.assertRaisesRegex(ValueError, "changed labels"):
                self.tape.save(self.path)
        self.assertEqual(self.path.read_bytes(), b"original")
