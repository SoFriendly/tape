from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from tape import chat_blocks as c
from tape.transcript import messages


def rows(n):
    rng = Random(3)
    return [
        [
            {
                "campaign": "01" * 16,
                "turn": i // 3,
                "role": "player",
                "part": 0,
                "parts": 1,
                "text": rng.randbytes(80).hex() + "🧭\0",
            },
            [],
        ]
        for i in range(n)
    ]


class ChatBlockTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "chat.hevc"

    def test_centered_widths(self):
        source = rows(129)
        for bits in c.WIDTHS:
            with self.subTest(bits=bits):
                path = self.path.with_suffix(f".{bits}.hevc")
                c.export(source, path, 64, luma_bits=bits)
                log = c.ChatArchive(path)
                for i in (128, 64, 0, 63):
                    self.assertEqual(source[i], log[i])

    def test_luma_range(self):
        values = np.full((1, 64, 64), 512, np.uint16)
        with self.assertRaises(ValueError):
            c._unpack(values)
        values[0, 0, 0] = 596  # centered 8-bit marker
        for bad in (383, 640):
            values[0, -1, -1] = bad
            with self.assertRaises(ValueError):
                c._unpack(values)
        encoder = c.LiveEncoder(64, 64, quality=100)
        self.addCleanup(encoder.close)
        with self.assertRaises(ValueError):
            encoder.encode_luma10(values.astype(np.uint8))
        values[0, -1, -1] = 1024
        with self.assertRaises(ValueError):
            encoder.encode_luma10(values)

    def test_multipicture_read_and_existing_output(self):
        source = rows(530)
        c.export(source, self.path)
        log = c.ChatArchive(self.path)
        for i in (256, 255, 0, 529, 12):
            self.assertEqual(source[i], log[i])
        self.assertGreater(log.decoded_frames, 5)
        self.assertEqual(list(messages(log)), list(messages(source)))
        for i in (-1, 530, True):
            with self.assertRaises(IndexError):
                log[i]
        before = self.path.read_bytes()
        with self.assertRaises(FileExistsError):
            c.export(rows(2), self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_partial_reordered_mixed_and_modified(self):
        first, last = list(c.blocks(rows(128), 64))
        identity, _, _ = c.parse(last, 1, True)
        c.parse(first, 0, False, identity)
        other = next(c.blocks(rows(128), 64))
        for packet, k, final in (
            (last, 0, True),
            (first, 0, True),
            (other, 0, False),
            (first[:-1], 0, False),
            (first + b"\1", 0, False),
            (first[:60] + bytes([first[60] ^ 1]) + first[61:], 0, False),
        ):
            with self.assertRaises(ValueError):
                c.parse(packet, k, final, identity)

    def test_failed_hardware_verification_leaves_no_archive(self):
        with (
            patch.object(
                c, "vt_decode_y10", return_value=np.zeros((1, 64, 64), dtype=np.uint16)
            ),
            self.assertRaisesRegex(ValueError, "Non-exact"),
        ):
            c.export(rows(2), self.path)
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_truncated_video(self):
        c.export(rows(65), self.path, 64)
        log = c.ChatArchive(self.path)
        self.path.write_bytes(log.data[: log.offsets[1]])
        with self.assertRaisesRegex(ValueError, "Invalid transcript block"):
            c.ChatArchive(self.path)

    def test_incomplete_message_cannot_be_sealed(self):
        source = rows(1)
        source[0][0]["parts"] = 2
        with self.assertRaisesRegex(ValueError, "Incomplete transcript message"):
            c.export(source, self.path)
        self.assertFalse(self.path.exists())
