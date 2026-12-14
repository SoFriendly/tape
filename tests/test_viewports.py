from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import numpy as np

from tape import Tape
from tape.grid import _HEADER


class ViewportTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "scene"
        self.frames = np.random.default_rng(55).integers(
            256, size=(67, 64, 128), dtype=np.uint8
        )
        self.frames[0, 0, 0] = 0
        self.frames[1, 1, 1] = 255
        self.tape = Tape(255)
        for frame in self.frames:
            self.tape.record(frame)
        self.origins = [(0, 0), (-1, -1), (1, 1), (-(2**31), 0)] + [
            (2**31 - 1, 10)
        ] * 63

    def test_world_queries(self):
        for codec in ("motion", "aligned", "xor", "zstd"):
            with self.subTest(codec=codec):
                self.tape.save_indexed(
                    self.path,
                    codec=codec,
                    quality=20,
                    interval=64,
                    origins=self.origins,
                )
                with Tape.open(self.path) as reader:
                    self.assertFalse(reader.origins.flags.writeable)
                    self.assertIsNone(reader.last_seen(129, 1))
                    self.assertIsNone(reader.last_seen(1, 65))
                    self.assertEqual(reader.decoded_frames, 0)
                    self.assertEqual(reader.last_seen(0, 0, at_or_before=0), (0, 0))
                    self.assertEqual(reader.last_seen(0, 0), (1, 255))
                    self.assertEqual(
                        reader.last_seen(-(2**31), 0), (3, int(self.frames[3, 0, 0]))
                    )
                    self.assertEqual(reader.decoded_frames, 64)
                    self.assertEqual(
                        reader.last_seen(2**31 + 126, 73),
                        (66, int(self.frames[-1, -1, -1])),
                    )
                    self.assertEqual(reader.decoded_frames, 67)
                    if codec == "motion":
                        self.assertGreater(sum(e[2] for e in reader.entries), 0)
                    for i in reversed(range(67)):
                        np.testing.assert_array_equal(reader.recall(i), self.frames[i])
                    with self.assertRaises(IndexError):
                        reader.last_seen(1, 1, at_or_before=67)

    def test_long_gap(self):
        tape = Tape()
        frame = np.zeros((64, 64), dtype=np.uint8)
        for _ in range(4100):
            tape.record(frame)
        tape.save_indexed(
            self.path, codec="aligned", interval=16, origins=[(0, 0)] + [(64, 0)] * 4099
        )
        with Tape.open(self.path) as reader:
            self.assertEqual(reader.last_seen(63, 63), (0, 0))
            self.assertEqual(reader.decoded_frames, 16)

    def test_index(self):
        for bad in (None, self.origins[:-1], np.zeros((67, 2)), [(0, 2**31)] * 67):
            with self.assertRaises(ValueError):
                self.tape.save_indexed(self.path, codec="aligned", origins=bad)
        self.tape.save_indexed(self.path, codec="aligned", origins=self.origins)
        data = bytearray(self.path.read_bytes())
        data[_HEADER.size + 32] ^= 1
        self.path.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "Index verification"):
            Tape.open(self.path)

    def test_no_origins(self):
        self.tape.save_indexed(self.path, codec="motion", quality=100)
        with Tape.open(self.path) as reader:
            self.assertEqual(reader.interval, 64)
            with self.assertRaises(ValueError):
                reader.last_seen(0, 0)
            np.testing.assert_array_equal(reader.recall(66), self.frames[66])
