from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from tape import Tape
from tape.grid import GridReader, _decode
from tape.vt_native import vt_decode_labels, vt_decode_y10, vt_encode_y10


class GridTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "map.cart"
        self.data = np.random.default_rng(4).integers(
            0, 6, (23, 64, 128), dtype=np.uint8
        )
        self.tape = Tape()
        for frame in self.data:
            self.tape.record(frame)

    def test_range_reader_fetches_one_verified_block_per_miss(self):
        for codec in ("motion", "zstd", "aligned"):
            origins = [(i, 0) for i in range(len(self.data))]
            self.tape.save_indexed(
                self.path, codec=codec, interval=10, quality=20, origins=origins
            )
            raw = self.path.read_bytes()
            with Tape.open(self.path) as stored:
                manifest = stored.export_index()
                blocks = stored.entries
            calls = []

            def fetch(start, length, calls=calls, raw=raw):
                calls.append((start, length))
                return raw[start : start + length]

            with GridReader.from_index(manifest, fetch) as reader:
                self.assertEqual(reader.export_index(), manifest)
                self.assertEqual(calls, [])
                for turn in (22, 20, 9, 0, 10):
                    np.testing.assert_array_equal(reader.recall(turn), self.data[turn])
                self.assertEqual(
                    calls, [(blocks[i][0], sum(blocks[i][1:3])) for i in (2, 0, 1)]
                )
            with self.assertRaises(ValueError):
                reader.recall(10)

    def test_bad_range_cannot_replace_verified_block(self):
        self.tape.save_indexed(self.path, codec="zstd", interval=10)
        with Tape.open(self.path) as stored:
            manifest = stored.export_index()
        raw = self.path.read_bytes()
        for invalid in (
            manifest[:-1],
            manifest + b"x",
            manifest[:-1] + bytes([manifest[-1] ^ 1]),
        ):
            with self.assertRaises(ValueError):
                GridReader.from_index(invalid, lambda *_: self.fail("unexpected fetch"))
        with GridReader.from_index(
            manifest,
            lambda start, n: raw[start : start + n - int(start > len(manifest))],
        ) as reader:
            reader.recall(0)
            with self.assertRaisesRegex(ValueError, "exact grid"):
                reader.recall(10)
            np.testing.assert_array_equal(reader.recall(1), self.data[1])
            self.assertEqual(reader.decoded_frames, 10)

    def test_partial_read(self):
        for method in ("hevc", "xor", "zstd"):
            self.tape.save_indexed(self.path, codec=method, interval=10, quality=20)
            with Tape.open(self.path) as reader:
                self.assertEqual(reader.decoded_frames, 0)
                for i, total in [
                    (22, 3),
                    (20, 3),
                    (9, 13),
                    (0, 13),
                    (10, 23),
                    (19, 23),
                    (22, 26),
                ]:
                    frame = reader.recall(i)
                    np.testing.assert_array_equal(frame, self.data[i])
                    frame.fill(0)
                    self.assertEqual(reader.decoded_frames, total)
                self.assertRaises(IndexError, reader.recall, -1)
                self.assertRaises(IndexError, reader.recall, 23)
            self.assertRaises(ValueError, reader.recall, 3)

    def test_corrections(self):
        def altered(stream, shape):
            grid = _decode(stream, shape)
            grid[0, 0, 0] ^= 1
            return grid

        with patch("tape.grid._decode", side_effect=altered):
            self.tape.save_indexed(self.path, interval=10)
            with Tape.open(self.path) as reader:
                self.assertGreater(reader.entries[0][2], 0)
                np.testing.assert_array_equal(reader.recall(0), self.data[0])
        with Tape.open(self.path) as reader:
            self.assertRaises(ValueError, reader.recall, 0)

    def test_unrelated_block_not_read(self):
        self.tape.save_indexed(self.path, codec="xor", interval=10)
        with Tape.open(self.path) as reader:
            start = reader.entries[0][0]
        with self.path.open("r+b") as f:
            f.seek(start)
            f.write(bytes(4))
        with Tape.open(self.path) as reader:
            np.testing.assert_array_equal(reader.recall(22), self.data[22])
        damaged = bytearray(self.path.read_bytes())
        damaged[30] ^= 1
        self.path.write_bytes(damaged)
        self.assertRaises(ValueError, Tape.open, self.path)

    def test_native_rounding(self):
        stream = vt_encode_y10(self.data.astype(np.uint16) * 128, quality=60)
        size = {"expected_frames": 23, "width": 128, "height": 64}
        original = vt_decode_y10(stream, **size)
        np.testing.assert_array_equal(
            vt_decode_labels(stream, **size), (original + 64) >> 7
        )

    def test_atomic_and_limits(self):
        self.path.write_bytes(b"keep")
        with patch("tape.grid._pack", side_effect=RuntimeError):
            self.assertRaises(RuntimeError, self.tape.save_indexed, self.path)
        self.assertEqual(self.path.read_bytes(), b"keep")
        high = Tape(255)
        high.record(np.full((64, 64), 255))
        self.assertRaises(ValueError, high.save_indexed, self.path)
        high.save_indexed(self.path, codec="xor")
        with Tape.open(self.path) as reader:
            self.assertTrue((reader.recall(0) == 255).all())
