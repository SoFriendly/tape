from functools import partial
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from tape import video_memory as video
from tape.campaign import dump


class TileTests(TestCase):
    def test_all_values_and_tile_order(self):
        source = np.arange(8192, dtype=np.uint8).reshape(2, 64, 64)
        encoded = video._tile_luma(source)
        self.assertEqual(encoded[0, :4, :4].tobytes(), bytes(range(128, 144)))
        self.assertTrue(np.array_equal(video._untile_luma(encoded), source))

    def test_high_bit_corruption(self):
        pixels = np.zeros((64, 64), np.uint8)
        pixels[0, :4] = list(b"TVM2")
        damaged = video._tile_luma(pixels[None]).astype(np.uint16)
        damaged[0, 2, 1] += 256
        with self.assertRaisesRegex(ValueError, "Invalid tiled"):
            video._normalize_luma(damaged)
        with (
            patch.object(video, "vt_decode_y10", return_value=damaged),
            self.assertRaisesRegex(ValueError, "Non-exact"),
        ):
            from unittest.mock import Mock

            enc = Mock()
            enc.encode_luma.return_value = [video._VPS]
            video._compact(enc, [pixels])

    def test_split_luma_and_bounds(self):
        source = np.zeros((1, 64, 64), np.uint8)
        source[0, :32] = np.arange(2048, dtype=np.uint8).reshape(32, 64)
        source[0, 0, 0] = ord("T")
        encoded = video._split_luma(source)
        self.assertEqual(encoded[0, 0, 0], 516)
        self.assertTrue(np.array_equal(video._normalize_luma(encoded), source))
        for bad in (503, 520):
            encoded[0, 1, 1] = bad
            with self.assertRaisesRegex(ValueError, "four-bit"):
                video._normalize_luma(encoded)

    def test_seven_bit_bounds(self):
        logical = np.zeros((2, 64, 64), np.uint8)
        logical[:, :56] = np.arange(7168, dtype=np.uint8).reshape(2, 56, 64)
        logical[:, 0, 0] = ord("T")
        encoded = video._seven_luma(logical)
        self.assertTrue(np.array_equal(video._unpack_seven(encoded), logical))
        for bad in (447, 576):
            encoded[0, -1, -1] = bad
            with self.assertRaisesRegex(ValueError, "seven-bit"):
                video._normalize_luma(encoded[:1])

    def test_split_mixed_batch(self):
        source = np.zeros((3, 64, 64), np.uint8)
        source[:, 0, 0] = ord("T")
        source[0, 31, -1] = 255
        source[1, 32, 0] = 1
        source[1, 55, -1] = 255
        source[2, 56, 0] = 1
        encoder = video.LiveEncoder(64, 64, quality=100)
        self.addCleanup(encoder.close)
        packets = video._compact(encoder, source, nibbles=True)
        for i, marker in enumerate((516, 468, 596)):
            samples = video.vt_decode_y10(
                packets[i], expected_frames=1, width=64, height=64
            )
            self.assertEqual(samples[0, 0, 0], marker)
            self.assertTrue(
                np.array_equal(video._normalize_luma(samples)[0], source[i])
            )

    def test_split_prefix_reuses_direct_tail(self):
        source = np.zeros((1, 64, 64), np.uint8)
        source[0, 0, 0] = ord("T")
        source[0, 55, -1] = 129
        tail = np.arange(8192, dtype=np.uint8).reshape(2, 64, 64)
        tail[0, 0, :4] = list(b"TVM5")
        encoder = video.LiveEncoder(64, 64, quality=100)
        self.addCleanup(encoder.close)
        cache = {}
        first = video._compact(encoder, source, tail=tail, reuse=cache, nibbles=True)
        self.assertEqual(set(cache), {frame.tobytes() for frame in tail})
        source[0, 55, -1] = 0
        second = video._compact(encoder, source, tail=tail, reuse=cache, nibbles=True)
        self.assertEqual(first[1], second[1])
        for packet, marker in ((first[0], 468), (second[0], 516)):
            samples = video.vt_decode_y10(
                packet, expected_frames=1, width=64, height=64
            )
            self.assertEqual(samples[0, 0, 0], marker)

    def test_centered_range(self):
        samples = np.full((1, 64, 64), 512, np.uint16)
        samples[0, 0, 0] = 596
        for bad in (383, 640):
            samples[0, -1, -1] = bad
            with self.assertRaisesRegex(ValueError, "Invalid centered"):
                video._normalize_luma(samples)

    def test_centered_resume_and_stream(self):
        rows = [[{"turn": t}, [{"action": "look"}]] for t in range(194)]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "resume.hevc"
            for start, end, centered in (
                (0, 66, False),
                (66, 131, True),
                (131, 194, False),
            ):
                with video.VideoJournal(
                    path, indexed=True, centered=centered
                ) as writer:
                    for row in rows[start:end]:
                        writer.record(*row)
                with video.VideoMemory(path) as game:
                    self.assertEqual(game[end - 1], rows[end - 1])
                    self.assertIsNotNone(game.event_directory)
            with video.VideoMemory(path) as game:
                for i, marker in enumerate((212, 596, 212, 212)):
                    samples = video.vt_decode_y10(
                        game._packet(i), expected_frames=1, width=64, height=64
                    )
                    self.assertEqual(samples[0, 0, 0], marker)
                order = [192, 66, 130, 0, 64, 129]
                self.assertEqual(game.recall_many(order), [rows[i] for i in order])
            self.assertEqual(
                list(video.receive(BytesIO(path.read_bytes()))),
                [dump(row).encode() for row in rows],
            )

    def test_resume_direct_and_stream_mixed(self):
        rows = [[{"turn": t}, [{"action": "look"}]] for t in range(193)]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "mixed.hevc"
            with patch.object(video, "_compact", partial(video._compact, tiled=False)):
                video.save_video(path, rows[:130], shared=True)
            with video.VideoMemory(path) as game:
                first = game._packet(0)
                self.assertEqual(game[129], rows[129])
            with video.VideoJournal(path, shared=True) as game:
                for row in rows[130:]:
                    game.record(*row)
            with video.VideoMemory(path) as game:
                self.assertEqual(game._packet(0), first)
                for index, marker in ((0, 84), (2, 212)):
                    samples = video.vt_decode_y10(
                        game._packet(index), expected_frames=1, width=64, height=64
                    )
                    self.assertEqual(samples[0, 0, 0], marker)
                order = [165, 64, 192, 0, 129]
                self.assertEqual(game.recall_many(order), [rows[i] for i in order])
            self.assertEqual(
                list(video.receive(BytesIO(path.read_bytes()))),
                [dump(row).encode() for row in rows],
            )
