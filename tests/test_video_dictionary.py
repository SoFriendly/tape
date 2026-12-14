import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape.campaign import dump
from tape.video_memory import (
    VideoBuffer,
    VideoJournal,
    VideoMemory,
    _decode_packet,
    _pixels,
    receive,
)


def history(n=400):
    return [
        [
            {"room": ("inn", "well", "cellar", "forest")[i // 64 % 4], "turn": i},
            [{"action": "look"}],
        ]
        for i in range(n)
    ]


class DictionaryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "entry.hevc"

    def write(self, rows):
        with VideoJournal(self.path, indexed=True) as writer:
            for i in range(0, len(rows), 128):
                chunk = rows[i : i + 128]
                directory = writer.event_directory
                for t, row in enumerate(chunk, i):
                    directory = directory.extended(t, *row)
                writer._record_chunk([dump(row).encode() for row in chunk], directory)

    def test_cold_seeks_and_resume(self):
        rows = history()
        self.write(rows)
        with VideoMemory(self.path) as game:
            self.assertEqual(game.decoded_frames, 2)
            self.assertGreater(len(game.learned), len(game.base))
            self.assertEqual(game.learned[: len(game.base)], game.base)
            self.assertEqual(_pixels(game._packet(3), 1)[0, 0, :4].tobytes(), b"TVM7")
            self.assertEqual(_pixels(game._packet(5), 1)[0, 0, :4].tobytes(), b"TVM8")
            for i in [89, 134, 333, 198, 64, 0, 399]:
                before = game.decoded_frames
                self.assertEqual(game[i], rows[i])
                self.assertEqual(game.decoded_frames, before + 1)
            with self.assertRaises(ValueError):
                _decode_packet(game._packet(5), learned=game.base)
        with VideoJournal(self.path, indexed=True) as journal:
            journal.record(*rows[0])
            self.assertEqual(journal[65], rows[65])
            self.assertEqual(journal[322], rows[322])
        data = self.path.read_bytes()
        self.assertEqual(
            list(map(json.loads, receive(BytesIO(data)))), rows + [rows[0]]
        )
        with VideoBuffer.from_bytes(data) as buffer:
            buffer.record(*rows[1])
            self.assertEqual(list(buffer), rows + rows[:2])
            with VideoBuffer.from_bytes(b"".join(buffer.snapshot())) as other:
                self.assertEqual(list(other), rows + rows[:2])

    def test_no_space_for_dictionary(self):
        rows = history()
        for i in (0, 64, 128, 192):
            rows[i][0]["room"] = chr(97 + i // 64) * 1300 + str(i)
        self.write(rows)
        with VideoMemory(self.path) as game:
            self.assertFalse(game.learned)
            self.assertEqual(list(game), rows)

    def test_anchor_after_per_turn_reopen(self):
        rows = history(257)
        self.write(rows[:256])
        with VideoJournal(self.path, indexed=True) as writer:
            writer.record(*rows[256])
        with VideoMemory(self.path) as game:
            self.assertTrue(game.learned)
            self.assertEqual(list(game), rows)

    def test_local_fragment_overflow_retries_first_dictionary(self):
        from tape.video_memory import _prepare

        base = (b"[{",)
        full = base + tuple(str(n).encode() for n in range(254))
        pixels, _, compact = _prepare(
            bytes(16), 320, [b'[{"room":"library"},[]]'], True, True, base, learned=full
        )
        self.assertTrue(compact)
        self.assertEqual(pixels[0, 0, :4].tobytes(), b"TVM3")
