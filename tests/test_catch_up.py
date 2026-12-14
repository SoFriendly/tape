import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import LiveTape
from tape.live import _decode


class CatchUpTests(TestCase):
    def test_fixed_range_and_late_arrival(self):
        with LiveTape(max_delay=60, batch_size=8) as tape:
            for i in range(5):
                tape.put(
                    {"v": i, "other": "hidden"},
                    agent="a",
                    concepts=["Game" if i % 2 == 0 else "other"],
                    time_ms=5 - i,
                )
            page = tape.catch_up(concept="game", fields=["v"], limit=2)
            self.assertTrue(page["more"])
            self.assertEqual(
                [r["value"] for r in page["records"]], [{"v": 0}, {"v": 2}]
            )
            cursor = json.loads(json.dumps(page["cursor"]))
            tape.put({"v": 5}, agent="b", concepts=["game"], time_ms=0)
            tape.flush()
            page = tape.catch_up(cursor=cursor)
            self.assertEqual(page, tape.catch_up(cursor=cursor))
            self.assertFalse(page["more"])
            self.assertEqual([r["id"] for r in page["records"]], [5])
            tape.put("noise", agent="b")
            page = tape.catch_up(cursor=page["cursor"])
            self.assertEqual([r["id"] for r in page["records"]], [6])
            self.assertEqual(page["cursor"]["after"], 7)
            self.assertFalse(tape.catch_up(cursor=page["cursor"])["records"])

    def test_restart_and_eviction(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "stream"
            with LiveTape(path, codec="zstd", max_segments=1, max_delay=60) as t:
                initial = t.catch_up()["cursor"]
                t.put("a", agent="a")
                t.put("b", agent="a")
                t.flush()
                cursor = t.catch_up(limit=1)["cursor"]
                complete = t.catch_up()["cursor"]
            with LiveTape(path, codec="hevc", max_segments=1, max_delay=60) as t:
                self.assertEqual(t.catch_up(cursor=cursor)["records"][0]["value"], "b")
                t.put("c", agent="b")
                t.flush()
                self.assertEqual(t.catch_up(cursor=cursor)["status"], "expired")
                self.assertEqual(t.catch_up(cursor=initial)["records"], [])
                self.assertTrue(t.catch_up()["truncated"])
                self.assertEqual(
                    t.catch_up(cursor=complete)["records"][0]["value"], "c"
                )
            with LiveTape(codec="zstd") as other:
                for _ in range(4):
                    other.put("other", agent="b")
                self.assertEqual(other.catch_up(cursor=complete)["status"], "reset")

    def test_segment_reuse_and_checksums(self):
        with LiveTape(batch_size=4, max_delay=60) as tape:
            values = [None, False, 2, "", ["a", "b"], {"雪": 0}, 1.5, True]
            for value in values:
                tape.put(value, agent="bot")
            tape.flush()
            with patch("tape.live._decode", wraps=_decode) as decode:
                page = tape.catch_up()
                self.assertEqual(decode.call_count, 2)
            self.assertEqual([x["value"] for x in page["records"]], values)
            with tape.db:
                tape.db.execute("UPDATE memories SET digest=zeroblob(32) WHERE id=8")
            with self.assertRaises(RuntimeError):
                tape.catch_up()

    def test_bad_cursor(self):
        with LiveTape(codec="zstd") as tape:
            c = tape.catch_up()["cursor"]
            for kwargs in (
                {"limit": 65},
                {"limit": True},
                {"cursor": {}},
                {"cursor": c, "fields": ["x"]},
                {"cursor": c | {"through": 0}},
                {"cursor": c | {"after": -2}},
            ):
                with self.assertRaises(ValueError):
                    tape.catch_up(**kwargs)

    def test_mixed_storage(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "mixed"
            for codec in ["zstd", "hevc", "hybrid"]:
                with LiveTape(path, codec=codec, max_delay=60) as tape:
                    tape.put({"name": codec}, agent="writer", concepts=["x"])
            with LiveTape(path, max_delay=60) as tape:
                tape.put({"name": "pending"}, agent="writer", concepts=["x"])
                page = tape.catch_up(concept="X")
                self.assertEqual(
                    [r["value"]["name"] for r in page["records"]],
                    ["zstd", "hevc", "hybrid", "pending"],
                )
                self.assertEqual([tape.recall(i) for i in range(1, 5)], page["records"])
                with self.assertRaises(ValueError):
                    tape.catch_up(fields=["absent"])
