"""Atomic live ingestion and ordering across transaction boundaries."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase

from tape import LiveTape


class PutManyTests(TestCase):
    def test_reject_partial_input(self):
        with LiveTape(codec="zstd", batch_size=2, max_delay=60) as tape:
            for batch in (
                [],
                [(1, 1), (2, 2), (3, 3)],
                [(4, 1), (-1, 2)],
                [(1, "ok"), (2, "x" * 4096)],
            ):
                with self.assertRaises(ValueError):
                    tape.put_many(iter(batch), agent="game")
                self.assertEqual(tape.find(), [])
            self.assertEqual(tape.put(None, agent="game"), 1)

    def test_transaction_rollback(self):
        with LiveTape(codec="zstd", batch_size=4, max_delay=60) as tape:
            tape.db.execute("""CREATE TRIGGER reject_second BEFORE INSERT ON staging
                    WHEN NEW.id=2 BEGIN SELECT RAISE(ABORT, 'failure'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                tape.put_many([(1, True), (2, False)], agent="game", concepts=["trial"])
            self.assertEqual(tape.find(), [])
            self.assertEqual(tape.pending, 0)
            for table in ("staging", "tags"):
                self.assertEqual(
                    tape.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0
                )
            tape.db.execute("DROP TRIGGER reject_second")
            self.assertEqual(
                tape.put_many([(1, True), (2, False)], agent="game"), [1, 2]
            )

    def test_cross_segment(self):
        with LiveTape(codec="splice", batch_size=3, max_delay=60) as tape:
            tape.put("first", agent="a")
            values = ["repeat" * 40 + str(i) for i in range(3)]
            ids = tape.put_many(
                zip([8, 3, 8], values, strict=True),
                agent="b",
                concepts=["Quest", "quest"],
            )
            self.assertEqual(ids, [2, 3, 4])
            self.assertEqual(tape.recall(concept="quest", until_ms=4)["id"], 3)
            tape.flush()
            self.assertEqual(tape.batches, 2)
            records = tape.catch_up(concept="quest")["records"]
            self.assertEqual([r["value"] for r in records], values)
            self.assertEqual([r["agent"] for r in records], ["b"] * 3)

    def test_concurrent_groups(self):
        with LiveTape(codec="zstd", batch_size=8, max_delay=60) as tape:

            def write(i):
                return tape.put_many(enumerate([i] * 7), agent=str(i))

            with ThreadPoolExecutor(max_workers=4) as pool:
                groups = list(pool.map(write, range(16)))
            tape.flush()
            for i, ids in enumerate(groups):
                self.assertEqual(ids, list(range(ids[0], ids[0] + 7)))
                for key in ids:
                    self.assertEqual(tape.recall(key)["value"], i)
