"""Numbered attempts preserve event positions through compression and restart."""

import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.campaign import Campaign
from tape.journal import Journal, JournalReader
from tape.recall import Reader

PLAN = {"terms": ["look"], "which": 3, "offset": 0, "field": "event.player"}


def look(label, success=True):
    return {"action": "look", "succeeded": success, "player": label}


def populate(game):
    game.record({"n": 0}, [])
    game.record({"n": 1}, [look("a"), look("b", False), look("c")])
    game.record({"n": 2}, [look("d", False)])
    game.record({"n": 3}, [look("e"), look("f", False)])
    game.record({"n": 4}, [look("g")])


class OrdinalTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "game"

    def check_reader(self, reader):
        for status, labels in [(None, "abcdefg"), (True, "aceg"), (False, "bdf")]:
            plan = PLAN if status is None else PLAN | {"succeeded": status}
            for i, label in enumerate(labels, 1):
                self.assertEqual(reader.lookup(plan | {"which": i}).value, label)
            self.assertEqual(
                reader.lookup(plan | {"which": len(labels) + 1}).status, "unknown"
            )
        self.assertEqual(reader.lookup(PLAN).event, 2)
        answer = reader.lookup(PLAN | {"field": "state.n", "offset": -1, "which": 4})
        self.assertEqual((answer.anchor, answer.turn, answer.value), (2, 1, 1))
        for n in (True, False, 0, -1, 1.0, 2**63):
            self.assertEqual(reader.lookup(PLAN | {"which": n}).status, "invalid")
        self.assertEqual(reader.lookup(PLAN | {"terms": ["a"]}).status, "invalid")

    def test_tail_and_reopen(self):
        with Journal(self.path, interval=2) as game:
            populate(game)
            self.check_reader(JournalReader(game, ["look"]))
        with Journal(self.path, interval=3) as game:
            reader = JournalReader(game, ["look"])
            self.assertEqual(reader.lookup(PLAN | {"which": 99999}).status, "unknown")
            self.assertEqual(game.blocks_read, 0)
            self.assertEqual(reader.lookup(PLAN | {"which": 7}).value, "g")
            self.assertEqual(game.blocks_read, 1)
            self.check_reader(reader)
            game.record({"n": 5}, [look("h")])
            self.assertEqual(reader.lookup(PLAN | {"which": 8}).value, "h")
        with Journal(self.path) as game:
            self.assertEqual(
                JournalReader(game, ["look"]).lookup(PLAN | {"which": 8}).value, "h"
            )

    def test_legacy_and_memory(self):
        memory = Campaign()
        populate(memory)
        self.check_reader(Reader(memory, ["look"]))
        with Journal(self.path) as game:
            game.db.executescript("DROP TABLE ranks; PRAGMA user_version=3;")
        with Journal(self.path, interval=2) as game:
            populate(game)
            self.check_reader(JournalReader(game, ["look"]))

    def test_missing_status(self):
        with Journal(self.path, interval=2) as game:
            populate(game)
            game.record({"n": 5}, [{"action": "look", "player": "unlabelled"}])
            reader = JournalReader(game, ["look"])
            self.assertEqual(
                reader.lookup(PLAN | {"succeeded": True}).status, "unknown"
            )
            self.assertEqual(reader.lookup(PLAN | {"which": 8}).value, "unlabelled")

    def test_rollback(self):
        with Journal(self.path, interval=2) as game:
            game.record({"n": 0}, [look("a")])
            game.db.execute("""CREATE TRIGGER fail BEFORE DELETE ON pending BEGIN
            SELECT RAISE(ABORT, 'abort'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                game.record({"n": 1}, [look("b")])
            self.assertEqual(
                game.db.execute("SELECT count(*) FROM ranks").fetchone()[0], 0
            )
            game.db.execute("DROP TRIGGER fail")
            game.record({"n": 1}, [look("c")])
            self.assertEqual(
                JournalReader(game, ["look"]).lookup(PLAN | {"which": 2}).value, "c"
            )

    @patch("tape.recall.qwen")
    def test_language(self, model):
        memory = Campaign()
        populate(memory)
        reader = Reader(memory, ["look"])
        model.return_value = (json.dumps(PLAN | {"which": "first"}), 15)
        for rank in ("11st", "3th", "0th", "twenty-third", "2,22nd"):
            self.assertEqual(
                reader.ask(f"What did I type on my {rank} attempt to look?")["answer"][
                    "status"
                ],
                "invalid",
            )
        model.assert_not_called()
        result = reader.ask("What did I type on my third failed attempt to look?")
        self.assertEqual(result["answer"]["value"], "f")
        self.assertEqual(result["plan"]["which"], 3)
        self.assertEqual(
            reader.ask("What did I type the 1,011th time I looked?")["answer"][
                "status"
            ],
            "unknown",
        )
