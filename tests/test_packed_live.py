"""Packed HEVC stream boundaries, repairs and mixed-codec reopens."""

import random
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import LiveTape
from tape.live import _decode_packed


class PackedLiveTests(TestCase):
    def test_page_boundaries(self):
        rng = random.Random(42)
        values = [
            "",
            None,
            False,
            "ü" * 2047,
            rng.randbytes(2047).hex(),
            {"tag": ["雪", 0, True]},
            42,
        ]
        with LiveTape(codec="packed", batch_size=8, max_delay=60) as tape:
            for v in values:
                tape.put(v, agent="a")
            self.assertEqual(tape.catch_up()["records"][3]["value"], values[3])
            tape.flush()
            self.assertEqual(tape.video_batches, 1)
            self.assertEqual(
                tape.db.execute("SELECT count FROM segments").fetchone()[0], 3
            )
            with patch("tape.live._decode_packed", wraps=_decode_packed) as decode:
                page = tape.catch_up()
                self.assertEqual(decode.call_count, 1)
            self.assertEqual([r["value"] for r in page["records"]], values)
            for i, v in reversed(list(enumerate(values, 1))):
                self.assertEqual(tape.recall(i)["value"], v)
            with tape.db:
                tape.db.execute("UPDATE memories SET frame=999999 WHERE id=4")
            with self.assertRaises(RuntimeError):
                tape.recall(4)

    def test_maximum_batch(self):
        with LiveTape(codec="packed", batch_size=64, max_delay=60) as tape:
            for i in range(64):
                tape.put(str(i).ljust(4094), agent="a")
            tape.flush()
            self.assertEqual(
                tape.db.execute("SELECT count FROM segments").fetchone()[0], 64
            )
            values = tape.catch_up(limit=64)["records"]
            self.assertEqual(
                [r["value"] for r in values], [str(i).ljust(4094) for i in range(64)]
            )
            with self.assertRaises(ValueError):
                tape.put("x" * 4095, agent="a")

    def test_repair_and_divergence(self):
        def damaged(*args):
            decoded = _decode_packed(*args)
            decoded[1] ^= 1
            decoded[4096] ^= 1
            return decoded

        with LiveTape(codec="packed", max_delay=60) as tape:
            with patch("tape.live._decode_packed", side_effect=damaged):
                tape.put("a" * 4093, agent="a")
                tape.put({"field": "b"}, agent="b")
                tape.flush()
                self.assertEqual(
                    tape.db.execute(
                        "SELECT count(*) FROM memories WHERE length(fix)>0"
                    ).fetchone()[0],
                    2,
                )
                self.assertEqual(tape.recall(2)["value"], {"field": "b"})
            with self.assertRaises(RuntimeError):
                tape.catch_up()

    def test_restart_and_mixed_segments(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "stream"
            with LiveTape(path, codec="hevc") as tape:
                tape.put("old", agent="a")
                cursor = tape.catch_up()["cursor"]
            with LiveTape(path, codec="packed", max_delay=60) as tape:
                tape.put("packed", agent="b")
                tape.put("second", agent="a")
            with LiveTape(path, codec="zstd") as tape:
                tape.put("cpu", agent="b")
                tape.flush()
                self.assertEqual(
                    [r["value"] for r in tape.catch_up(cursor=cursor)["records"]],
                    ["packed", "second", "cpu"],
                )
                self.assertEqual(tape.recall(1)["value"], "old")
