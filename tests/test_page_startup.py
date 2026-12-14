"""Batch warm-up must preserve boundaries, corrections and per-block verification."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.journal import Journal, JournalReader
from tape.spatial import SpatialBlock, SpatialEncoder, _decode_video


class PageStartupTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "journal"

    def test_mixed_pages(self):
        expected = []
        for codec, blocks in [("hevc", 17), ("zstd", 2), ("hevc", 4)]:
            with Journal(self.path, interval=8, codec=codec) as journal:
                for block in range(blocks):
                    for i in range(8):
                        tick = len(expected)
                        row = [
                            {"a": tick, "b": i % 3},
                            [{"action": "look", "succeeded": bool(i % 2)}],
                        ]
                        expected.append(row)
                        journal.record(*row)
        with (
            Journal(self.path, interval=8) as journal,
            patch("tape.spatial._decode_video", wraps=_decode_video) as decode,
        ):
            reader = JournalReader(journal, ["look"])
            reader.warm_history()
            self.assertEqual([call.args[1] for call in decode.call_args_list], [16, 5])
            self.assertEqual(
                reader.count("look", succeeded=True).value, len(expected) // 2
            )
            for i, row in enumerate(expected):
                self.assertEqual(journal.recall(i), row)
            self.assertEqual(journal.blocks_read, 23)

    def test_no_hardware_for_constant_or_cpu(self):
        for codec in ("hevc", "zstd"):
            with Journal(self.path, interval=4, codec=codec) as game:
                for i in range(12):
                    game.record({"v": 1 if codec == "hevc" else i}, [])
        with (
            Journal(self.path, interval=4) as game,
            patch("tape.spatial._decode_video", side_effect=AssertionError),
        ):
            self.assertEqual(game.warm_snapshots().length, 24)
            self.assertEqual(game.recall(23)[0], {"v": 11})

    def test_repair_and_wrong_decoder(self):
        def flipped(*args):
            frames = _decode_video(*args)
            frames[:, 0, 0] ^= 128
            return frames

        with patch("tape.spatial._decode_video", side_effect=flipped):
            with Journal(self.path, interval=8) as game:
                for i in range(32):
                    game.record({"v": i}, [])
            with Journal(self.path, interval=8) as game:
                game.warm_snapshots()
                self.assertEqual(
                    [game.recall(i)[0]["v"] for i in range(32)], list(range(32))
                )
        with Journal(self.path, interval=8) as game:
            with self.assertRaisesRegex(ValueError, "verification"):
                game.warm_snapshots()
            self.assertIsNone(game._snapshots)

    def test_missing_final_block(self):
        with Journal(self.path, interval=4) as game:
            for i in range(16):
                game.record({"x": i}, [])
            with game.db:
                game.db.execute("DELETE FROM blocks WHERE start=12")
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                game.warm_snapshots()
            self.assertIsNone(game._snapshots)

    def test_fallback_layout_and_untrusted_bytes(self):
        rows = [[{"x": i}, []] for i in range(1024)]
        with SpatialEncoder(layout="page") as encoder:
            payload = encoder.encode(rows)
        self.assertIsNone(SpatialBlock.page_video(payload))
        with self.assertRaises(ValueError):
            SpatialBlock.page_video(payload[:-1])

    def test_async_error_propagates(self):
        with Journal(self.path, interval=2) as game:
            for i in range(6):
                game.record({"x": i}, [])
            reader = JournalReader(game, ["look"])
            with (
                patch.object(SpatialBlock, "decode_pages", side_effect=RuntimeError),
                self.assertRaises(RuntimeError),
            ):
                reader.warm_history()
            self.assertIsNone(game._snapshots)
            self.assertIsNone(reader._events)
            reader.warm_history()
            self.assertEqual(game.recall(5)[0]["x"], 5)
