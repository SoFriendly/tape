"""Tag identity, bounded retention, and compatibility with original text tags."""

import sqlite3
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import LiveTape


class LiveIndexTests(TestCase):
    def test_eviction_and_reuse(self):
        with LiveTape(codec="zstd", batch_size=2, max_segments=1, max_delay=60) as tape:
            tape.put_many(
                [(9, "old"), (3, "late")], agent="a", concepts=["Old", " Common "]
            )
            tape.flush()
            tape.put(
                "first", time_ms=9, agent="b", concepts=["COMMON", "common", "Straße"]
            )
            tape.put("second", time_ms=9, agent="b", concepts=["STRASSE"])
            tape.flush()
            self.assertEqual(tape.concepts(), ["common", "strasse"])
            self.assertEqual([r["id"] for r in tape.find("straße")], [4, 3])
            self.assertEqual(tape.recall(3)["concepts"], ["common", "strasse"])
            self.assertEqual(tape.find("old"), [])
            tape.put("third", time_ms=2, agent="c", concepts=["OLD"])
            tape.flush()
            self.assertEqual(tape.concepts(), ["old"])
            self.assertEqual(tape.recall(concept="old")["value"], "third")
            self.assertEqual(tape.catch_up(concept="common")["records"], [])

    def test_sparse_page(self):
        with LiveTape(
            codec="zstd", batch_size=8, max_segments=None, max_delay=60
        ) as tape:
            for i in range(120):
                tape.put(
                    i,
                    time_ms=120 - i,
                    agent="bot",
                    concepts=[f"item-{i}", "odd" if i % 2 else "even"],
                )
            tape.flush()
            page = tape.catch_up(concept="odd", limit=64)
            self.assertEqual(
                [r["concepts"] for r in page["records"]],
                [[f"item-{i}", "odd"] for i in range(1, 120, 2)],
            )
            self.assertEqual(
                [r["id"] for r in tape.find("odd", until_ms=5)], [116, 118, 120]
            )
            self.assertEqual(
                [r["id"] for r in tape.find("even", after_id=115)], [117, 119]
            )
            self.assertEqual(len(tape.find(limit=100)), 100)
            self.assertEqual(len(tape.concepts()), 50)

    def test_legacy(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "old"
            with sqlite3.connect(path) as db:
                db.executescript("""
                CREATE TABLE tags(concept TEXT, memory INTEGER, PRIMARY KEY(concept,memory)) WITHOUT ROWID;
                CREATE TABLE memories(id INTEGER PRIMARY KEY AUTOINCREMENT,time_ms INTEGER,agent TEXT,raw BLOB,
                    size INTEGER,digest BLOB,segment INTEGER,frame INTEGER,fix BLOB);
                INSERT INTO memories VALUES(1,7,'bot',x'31',1,NULL,NULL,NULL,NULL);
                INSERT INTO tags VALUES('history',1);
                """)
                db.execute("UPDATE memories SET digest=?", (sha256(b"1").digest(),))
            db.close()
            with LiveTape(path, codec="zstd") as tape:
                self.assertEqual(tape.recall(concept="history", until_ms=7)["value"], 1)
                tape.put_many([(2, 2), (9, 3)], agent="bot", concepts=["history"])
                tape.flush()
            with LiveTape(path, codec="zstd") as tape:
                self.assertEqual([r["id"] for r in tape.find("history")], [3, 1, 2])
                self.assertEqual(
                    [r["value"] for r in tape.catch_up(concept="history")["records"]],
                    [1, 2, 3],
                )
                self.assertEqual(tape.concepts(), ["history"])
