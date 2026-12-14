import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from tape import Tape
from tape.grid import _compact, _split_sparse


class SparseGridTests(unittest.TestCase):
    def test_zero_one_full_overflow_and_dense(self):
        rng = np.random.default_rng(702)
        tape = Tape(255)
        frames = np.zeros((5 * 64 + 1, 64, 64), np.uint8)
        # 64 columns over 64 turns fill exactly one physical 64x64 frame.
        for block, count in enumerate((0, 1, 64, 65, 4096)):
            chunk = frames[block * 64 : block * 64 + 64]
            chunk.reshape(64, -1)[:, :count] = rng.integers(
                1, 256, (64, count), np.uint8
            )
            if count == 1:
                chunk[:-1] = 0
            prefix, packed = _compact(chunk, 3, threshold=2)
            self.assertEqual(len(packed), max(1, (count + 63) // 64))
            indices, shape, payload = _split_sparse(prefix, chunk.shape)
            self.assertEqual(len(indices), count)
            self.assertEqual(shape, packed.shape)
            self.assertEqual(payload, b"")
        frames[-1, 63, 63] = 255
        for frame in frames:
            tape.record(frame)
        with TemporaryDirectory() as tmp:
            for codec in ("sparse-steps", "sparse-motion"):
                path = Path(tmp) / codec
                tape.save_indexed(path, codec=codec, interval=64, quality=10)
                with Tape.open(path) as reader:
                    for t in reversed(range(len(frames))):
                        np.testing.assert_array_equal(reader.recall(t), frames[t])
                    self.assertEqual(reader.decoded_frames, len(frames))
                    if codec == "sparse-motion":
                        # A dense noisy block requires correction bytes beyond the mask.
                        offset, v, s, _ = reader.entries[4]
                        with path.open("rb") as f:
                            f.seek(offset + v)
                            _, _, payload = _split_sparse(f.read(s), (64, 64, 64))
                        self.assertTrue(payload)

    def test_dense_threshold(self):
        source = np.zeros((5, 64, 64), np.uint8)
        source[0, :16, :] = 1
        prefix, packed = _compact(source, 3)
        self.assertIs(packed, source)
        self.assertEqual(_split_sparse(prefix, source.shape), (None, source.shape, b""))
        self.assertEqual(len(_compact(source, 3, threshold=0.5)[1]), 2)
        source[0, 0, 0] = 0
        prefix, packed = _compact(source, 3)
        self.assertEqual(len(packed), 2)
        self.assertEqual(len(_split_sparse(prefix, source.shape)[0]), 1023)

    def test_invalid_mask(self):
        frames = np.zeros((4, 64, 64), np.uint8)
        prefix, _ = _compact(frames, 3)
        for bad in (
            None,
            b"",
            prefix[:-1],
            b"\xff" * 4,
            prefix[:4] + bytes(len(prefix) - 4),
        ):
            with self.assertRaises(OSError):
                _split_sparse(bad, frames.shape)
        with self.assertRaises(OSError):
            _split_sparse(prefix, (4, 128, 64))
