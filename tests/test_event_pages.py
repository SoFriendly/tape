import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import zstandard as zstd

from tape.event_feed import entry, resolve
from tape.event_pages import EventPages


def buy(tick, item="rope", success=True):
    return entry(
        "quest",
        tick,
        {"items": []},
        {"items": [item] if success else []},
        {"type": "buy", "item": item},
        "done",
        success=success,
    )


class EventPagesTests(unittest.TestCase):
    def test_resume_late_and_same_tick(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "game.db"
            with closing(EventPages(path)) as db:
                db.append([buy(1)], author="other")
                db.append(
                    [buy(2), buy(2, "map"), buy(2, success=False)], author="world"
                )
            with closing(EventPages(path, codec="splice", cache_pages=1)) as db:
                self.assertEqual(db.append([buy(1), buy(5)], author="world"), [5, 6])
            with closing(EventPages(path, cache_pages=1)) as db:

                def lookup(rank, side="after", ok=True):
                    return resolve(
                        db,
                        "quest",
                        "world",
                        "buy",
                        rank,
                        "items",
                        side,
                        success=ok,
                        argument={"item": "rope"},
                    )

                self.assertEqual(lookup(1)["id"], 5)
                self.assertEqual(lookup(2)["id"], 2)
                self.assertEqual(lookup(1, ok=False)["id"], 4)
                self.assertEqual(lookup(None)["id"], 6)
                self.assertEqual(lookup(2, "before")["value"], [])
                lookup(2)["value"].clear()
                self.assertEqual(lookup(2)["value"], ["rope"])
                with self.assertRaises(KeyError):
                    lookup(4)
                db.append([buy(0, success=None)], author="world")
                with self.assertRaises(ValueError):
                    lookup(1)

    def test_atomic_batch_and_missing_label(self):
        with closing(EventPages(":memory:")) as db:
            wrong = buy(1)
            wrong["concepts"].pop()
            with self.assertRaises(ValueError):
                db.append([buy(0), wrong], author="world")
            self.assertEqual(db.last, 0)
            row = entry(
                "quest",
                1,
                {"items": []},
                {"items": []},
                {"type": "buy"},
                "failed",
                success=False,
            )
            self.assertEqual(db.append([row], author="world"), [1])
            with self.assertRaises(ValueError):
                db.recall_event(
                    concept="quest:buy", author="world", argument={"item": "rope"}
                )

    def test_corrupt_directory_and_payload(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "game.db"
            with closing(EventPages(path)) as db:
                db.append([buy(1)], author="world")
                with db.db:
                    db.db.execute("UPDATE event_pages SET data=x'00'")
                with self.assertRaises(zstd.ZstdError):
                    db.recall_event(concept="quest:buy", author="world")

            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE event_pages SET directory=x'00'")
            with self.assertRaises(RuntimeError):
                EventPages(path)

    def test_seek_across_eviction_and_mixed_restart(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "quest.db"
            full = [buy(i) for i in range(64)]
            full[6]["value"]["outcome"] = "Míra watched the gate 🌇\nnext line"
            with closing(EventPages(path, codec="seek", cache_pages=0)) as db:
                db.append(full, author="world")
                db.append([buy(100)], author="world")
                for i in (6, 0, 63, 1, 2, 62):
                    actual = db.recall_event(
                        concept="quest:buy", author="world", occurrence=i + 1
                    )
                    self.assertEqual(actual["value"], full[i]["value"])
            with closing(EventPages(path, codec="zstd", cache_pages=1)) as db:
                db.append([buy(101)], author="world")
                for rank in [65, 66, 7, 65, 10, 66, 64]:
                    record = db.recall_event(
                        concept="quest:buy",
                        author="world",
                        occurrence=rank,
                        success=True,
                        argument={"item": "rope"},
                    )
                    self.assertEqual(record["id"], rank)
                self.assertEqual(record["value"], full[-1]["value"])
                self.assertGreater(db.page.cache_info().misses, 4)

    def test_seek_checks_payload_even_for_dictionary(self):
        with closing(EventPages(":memory:", codec="seek", cache_pages=0)) as db:
            db.append([buy(1), buy(2)], author="world")
            data = db.db.execute("SELECT data FROM event_pages").fetchone()[0]
            with db.db:
                db.db.execute(
                    "UPDATE event_pages SET data=?",
                    (data[:-1] + bytes([data[-1] ^ 1]),),
                )
            for rank in (1, 2):
                with self.assertRaises(RuntimeError):
                    db.recall_event(
                        concept="quest:buy", author="world", occurrence=rank
                    )

    def test_read_only_and_command_line(self):
        import json
        import os
        import subprocess
        import sys

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "game #3?.db"
            with self.assertRaises(sqlite3.OperationalError):
                EventPages(path, read_only=True)
            self.assertFalse(path.exists())
            with closing(EventPages(path, codec="seek")) as db:
                db.append([buy(1, "torch"), buy(2, "rope")], author="world")
            before = path.read_bytes()
            with (
                closing(EventPages(path, read_only=True)) as db,
                self.assertRaises(PermissionError),
            ):
                db.append([buy(3)], author="world")
            answer = subprocess.check_output(
                [
                    sys.executable,
                    "-c",
                    "from tape.feed import main;main()",
                    "ask-event",
                    "quest",
                    "items after my first successful rope purchase?",
                    "--fields",
                    "items",
                    "--actions",
                    "buy",
                    "--author",
                    "world",
                    "--archive",
                    str(path),
                ],
                env={k: v for k, v in os.environ.items() if k != "TAPE_TOKEN"},
            )
            self.assertEqual(json.loads(answer)["record"]["value"], ["rope"])
            self.assertEqual(path.read_bytes(), before)
