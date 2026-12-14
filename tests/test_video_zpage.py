from io import BytesIO
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import zstandard as zstd

from tape import video_memory as v
from tape.campaign import dump


def history(n):
    rng = Random(41)
    rows = []
    for i in range(n):
        text = (
            f"{chr(0x400 + i)} tells me "
            + "look beside the empty well for my silver ring. " * 4
            + rng.randbytes(8).hex()
        )
        rows.append([{"t": i}, [{"player": text, "action": "look", "succeeded": True}]])
    return rows


def append(writer, rows):
    index = writer.event_directory
    for turn, row in enumerate(rows, len(writer)):
        index = index.extended(turn, *row)
    writer._record_chunk([dump(r).encode() for r in rows], index)


class ZPageTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "play.hevc"

    def test_archive_stream_seek_append_and_legacy(self):
        rows = history(257)
        with (
            patch.object(v, "_compress_page", return_value=None),
            v.VideoJournal(self.path, indexed=True) as writer,
        ):
            append(writer, rows[:128])
        with v.VideoJournal(self.path, indexed=True) as writer:
            append(writer, rows[128:256])
            writer.record(*rows[-1])
        with v.VideoMemory(self.path) as game:
            before = game.decoded_frames
            order = [194, 128, 129]
            self.assertEqual(game.recall_many(order), [rows[i] for i in order])
            self.assertEqual(game.decoded_frames - before, 2)
            pixels = v._pixels(game._packet(2), 1)
            self.assertEqual(pixels[0, 0, :4].tobytes(), b"TVM5")
            self.assertEqual(pixels[0, 1, 0], ord("Z"))
            self.assertEqual(list(game), rows)
        data = self.path.read_bytes()
        self.assertEqual(
            list(v.receive(BytesIO(data))), [dump(r).encode() for r in rows]
        )
        with v.VideoBuffer.from_bytes(data) as game:
            self.assertEqual(game.event_directory.entry("look", True)[0], 257)
            self.assertEqual(list(game), rows)

    def test_single_submission_with_index_and_failure_rollback(self):
        rows = history(128)
        with v.VideoJournal(self.path, word_index=True) as writer:
            native = v.vt_decode_y10

            def damage(*args, **kwargs):
                y = native(*args, **kwargs)
                y[-1, 1, 0] ^= 256
                return y

            with (
                patch.object(v, "vt_decode_y10", side_effect=damage),
                self.assertRaisesRegex(ValueError, "Non-exact video tail"),
            ):
                # Force the last page into a second picture with long field names.
                rows[96][0]["x" * 3200] = True
                append(writer, rows)
            self.assertFalse(self.path.exists())
            self.assertFalse(writer._wide_cache)
            self.assertEqual(len(writer), 0)
            before = writer.encoder.batches
            append(writer, rows)
            self.assertEqual(writer.encoder.batches - before, 1)
        with v.VideoMemory(self.path) as game:
            self.assertEqual(list(game), rows)
            self.assertTrue(game.event_directory.word_filters)

    def test_strict_frame_and_padding(self):
        source = b"x" * 5000
        frame = v._compress_page(source)
        self.assertEqual(v._expand_page(frame), source)
        self.assertIsNone(v._compress_page(Random(11).randbytes(5000)))
        for bad in (
            frame + b"trailing",
            frame[:-1],
            b"broken",
            zstd.ZstdCompressor().compress(bytes(v._PAGE_LIMIT + 1)),
            zstd.ZstdCompressor(write_content_size=False).compress(source),
        ):
            with self.assertRaises(ValueError):
                v._expand_page(bad)
        with self.assertRaisesRegex(ValueError, "lengths"):
            v._wide_rows(
                (v._WIDE.pack(b"Z", len(frame), v.CAPACITY) + frame + b"X").ljust(
                    2 * v.CAPACITY, b"\0"
                ),
                1,
                0,
                True,
            )
