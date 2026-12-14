import json
from io import BytesIO
from unittest import TestCase

import zstandard as zstd

from tape import video_chat, video_memory
from tape.campaign import dump


def line(turn, role="prompt", text=None, campaign="ab" * 16):
    state = {
        "campaign": campaign,
        "turn": turn,
        "role": role,
        "part": 0,
        "parts": 1,
        "text": text if text is not None else f"{turn} > ",
    }
    return dump([state, []]).encode()


class ChatPages(TestCase):
    def test_exact_and_mixed(self):
        rows = [
            line(9000),
            line(9000, "player", "\0🧭\n"),
            line(9001, "host", 'a"b'),
            line(9256, "prompt", "Play 'take key'? [y/N] "),
        ]
        frame = video_chat.pack(rows)
        self.assertEqual(video_chat.unpack(frame, len(rows)), rows)
        self.assertIsNone(video_chat.pack([line(100), line(99)]))
        self.assertIsNone(video_chat.pack([line(100), line(356)]))
        self.assertIsNone(video_chat.pack([line(100), line(101, campaign="cc" * 16)]))
        self.assertIsNone(video_chat.pack([line(0, text="x" * 65536)]))

    def test_corruption(self):
        frame = video_chat.pack([line(123), line(124)])
        for bad, count in (
            (frame, 1),
            (frame, 3),
            (frame + frame, 2),
            (frame[:-1], 2),
            (zstd.compress(bytes(65537)), 2),
        ):
            with (
                self.subTest(count=count, length=len(bad)),
                self.assertRaises(ValueError),
            ):
                video_chat.unpack(bad, count)

    def test_video_and_fallback(self):
        rows = (
            [line(i) for i in range(64)]
            + [line(64, "host", "a" * 70000)]
            + [line(i) for i in range(65, 132)]
        )
        pixels, _, compact = video_memory._prepare(
            bytes(16), 0, rows[:64], False, True, ()
        )
        self.assertTrue(compact)
        self.assertEqual(pixels[0, 1, 0], ord("T"))
        stream = b"".join(video_memory.packets(map(json.loads, rows), columns=True))
        self.assertEqual(list(video_memory.receive(BytesIO(stream))), rows)
