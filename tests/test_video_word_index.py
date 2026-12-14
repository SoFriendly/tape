from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.campaign import dump
from tape.video_background import BackgroundVideo
from tape.video_events import EventDirectory, VideoReader
from tape.video_memory import VideoBuffer, VideoJournal, VideoMemory, receive
from tape.video_quotes import (
    _mask,
    _stride,
    decode_filters,
    encode_filters,
    extend_filters,
)
from tape.video_recall import remember


def row(t):
    text = {
        18: "my moonstone",
        127: "my MOONSTONE",
        128: "cafe\u0301",
        200: "doctor",
    }.get(t, f"plain {t}")
    return [{"t": t}, [{"player": text}, {"action": "note", "outcome": "hidden"}]]


class WordIndexTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "game.hevc"

    def test_embedding_reopen_and_stream(self):
        with (
            BackgroundVideo(self.path, batch_ms=10, word_index=True) as game,
            game._condition,
        ):
            for t in range(201):
                game.record(*row(t))
            reader = VideoReader(game)
            self.assertEqual(
                reader.ask('When did I mention "café"?')["answer"]["turn"], 128
            )
        with VideoJournal(self.path, indexed=True) as game:
            game.record({}, [{"player": "third moonstone"}])
        raw = self.path.read_bytes()
        with VideoBuffer.from_bytes(raw) as game:
            reader = VideoReader(game)
            self.assertEqual(len(game.event_directory.word_filters), 4)
            self.assertEqual(
                reader.ask('How often did I say "moonstone"?')["answer"]["value"], 3
            )
            self.assertEqual(
                reader.ask('When did I last mention "moonstone"?')["answer"]["turn"],
                201,
            )
            self.assertEqual(
                reader.ask('When did I mention "hidden"?')["answer"]["status"],
                "unknown",
            )
            self.assertFalse(reader.quote_index.groups)
            answers = iter([('["doctor"]', 3), ("[0]", 4)])
            self.assertEqual(
                remember(reader, "physician", lambda _: next(answers))["matches"][0][
                    "turn"
                ],
                200,
            )
            self.assertEqual(
                list(receive(BytesIO(raw))), [dump(r).encode() for r in game]
            )

    def test_upgrade_legacy_and_skip_unrelated_groups(self):
        with BackgroundVideo(self.path, batch_ms=10) as game:
            for i in range(201):
                game.record(*row(i))
        with VideoJournal(self.path, word_index=True) as game:
            game.record(*row(201))
        with (
            VideoMemory(self.path) as game,
            patch.object(game, "recall", wraps=game.recall) as get,
        ):
            report = VideoReader(game).ask('When did I mention "café"?')
            self.assertEqual(report["answer"]["turn"], 128)
            self.assertEqual({c.args[0] // 64 for c in get.call_args_list}, {2})

    def test_compaction_and_resume(self):
        filters = ()
        for t in range(24600):
            filters = extend_filters(filters, t, [{"player": f"word{t}"}])
            if t in (12287, 12288, 24575, 24576):
                data = encode_filters(filters)
                self.assertLess(len(data), 50000)
                filters, rest = decode_filters(data + b"[]", t + 1)
                self.assertEqual(rest, b"[]")
        stride = _stride(24600)
        self.assertEqual(stride, 256)
        for t in range(24600):
            bits = _mask([f"word{t}"])
            self.assertEqual(filters[t // stride] & bits, bits)

    def test_missing_filters_and_version_fallback(self):
        index = EventDirectory(word_index=True)
        index.add(0, *row(0))
        data = index.encode()
        self.assertEqual(data[:3], b"QF1")
        with self.assertRaises(ValueError):
            EventDirectory.decode(data[:131], 1)
        with self.assertRaises(ValueError):
            index.extended(3, *row(3))
        for raw in (data[:3] + bytes(3) + data[6:], index.encode(40)):
            restored = EventDirectory.decode(raw, 1)
            self.assertIsNone(restored.word_filters)
            self.assertEqual(restored.stats, index.stats)

    def test_hash_cache_is_bounded_and_does_not_change_filters(self):
        index = EventDirectory(word_index=True)
        filters = ()
        for turn in range(400):
            events = [{"player": f"an echo echo {turn} " + ("Æ" * 100)}]
            index = index.extended(turn, {}, events)
            filters = extend_filters(filters, turn, events)
        self.assertEqual(index.word_filters, filters)
        info = index._word_cache.cache_info()
        self.assertEqual(info.currsize, 256)
        self.assertGreater(info.hits, 700)
        saved = index.encode(65535)
        restored = EventDirectory.decode(saved, 400)
        self.assertIsNone(restored._word_cache)
        self.assertEqual(restored.encode(65535), saved)

    def test_index_picture_reuse_and_revalidation(self):
        from random import Random

        from tape import video_memory as video

        rng = Random(731)
        rows = [
            [{"t": i}, [{"player": "go " + rng.randbytes(96).hex() + " " + str(i)}]]
            for i in range(2304)
        ]

        def append(writer, start):
            chunk = rows[start : start + 128]
            directory = writer.event_directory
            for i, r in enumerate(chunk, start):
                directory = directory.extended(i, *r)
            writer._record_chunk([dump(r).encode() for r in chunk], directory)

        with VideoJournal(self.path, word_index=True) as writer:
            for start in range(0, 2176, 128):
                append(writer, start)
            self.assertEqual(writer.reader.base, ())
            old = self.path.read_bytes()
            original = video.vt_decode_y10

            def corrupt(*args, **kwargs):
                values = original(*args, **kwargs)
                if len(values) >= 5:
                    values[-2, 1, 0] ^= 1
                return values

            with (
                patch.object(video, "vt_decode_y10", side_effect=corrupt),
                self.assertRaisesRegex(ValueError, "Non-exact"),
            ):
                append(writer, 2176)
            self.assertEqual(self.path.read_bytes(), old)
            self.assertEqual(len(writer), 2176)
            with (
                patch.object(
                    writer.encoder, "encode_luma", wraps=writer.encoder.encode_luma
                ) as send,
                patch.object(video, "vt_decode_y10", wraps=original) as verify,
            ):
                append(writer, 2176)
                submitted = len(send.call_args.args[0])
                checked = verify.call_args.kwargs["expected_frames"]
                self.assertLessEqual(submitted, checked - 2)
        with VideoMemory(self.path) as reader:
            self.assertEqual(list(reader), rows)
