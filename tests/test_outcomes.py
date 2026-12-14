import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.campaign import Campaign
from tape.journal import Journal, JournalReader
from tape.play import ACTIONS, START, play
from tape.recall import Reader


class OutcomeTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "game"
        self.plan = {
            "field": "event.player",
            "which": "first",
            "offset": 0,
            "terms": ["unlock"],
        }

    def check_results(self, reader):
        for status, which, turn in [
            (True, "unique", 4),
            (False, "first", 1),
            (False, "second", 5),
            (False, "last", 6),
        ]:
            answer = reader.lookup(self.plan | {"which": which, "succeeded": status})
            self.assertEqual(answer.turn, turn)
            self.assertEqual(answer.value, str(turn))
        self.assertEqual(
            reader.lookup(self.plan | {"which": "unique", "succeeded": False}).status,
            "ambiguous",
        )
        self.assertEqual(reader.lookup(self.plan | {"succeeded": 1}).status, "invalid")
        self.assertEqual(
            reader.lookup(
                self.plan | {"terms": ["take key"], "succeeded": False}
            ).status,
            "unknown",
        )
        self.assertEqual(
            reader.lookup(
                self.plan
                | {"succeeded": True, "field": "state.inventory.key", "offset": -1}
            ).value,
            1,
        )
        self.assertEqual(
            reader.lookup(self.plan | {"terms": ["look"], "succeeded": True}).turn, 7
        )

    def test_success_and_failure(self):
        memory = Campaign()
        with Journal(self.path, interval=3) as db:
            for game in (db, memory):
                game.record(START, [])
                for i, action in enumerate(
                    [
                        "unlock",
                        "take key",
                        "go well",
                        "unlock",
                        "unlock",
                        "unlock",
                        "look",
                    ],
                    1,
                ):
                    play(game, str(i), action)
            self.check_results(Reader(memory, ACTIONS))
            self.check_results(JournalReader(db, ACTIONS))
        with Journal(self.path) as db:
            reader = JournalReader(db, ACTIONS)
            self.assertEqual(reader.lookup(self.plan | {"succeeded": True}).turn, 4)
            self.assertEqual(db.blocks_read, 1)
            self.assertGreater(db.cache[1].video_bytes, 0)
            self.check_results(reader)

    def test_unknown_and_rollback(self):
        with Journal(self.path, interval=2) as game:
            game.record(START, [])
            reader = JournalReader(game, ACTIONS)
            with (
                patch.object(game.encoder, "encode", side_effect=RuntimeError),
                self.assertRaises(RuntimeError),
            ):
                play(game, "failed", "unlock")
            self.assertEqual(
                reader.lookup(
                    self.plan | {"succeeded": False, "field": "state.player.hp"}
                ).status,
                "unknown",
            )
            game.record(START, [{"action": "unlock", "player": "old"}])
            play(game, "new", "unlock")
            self.assertEqual(reader.lookup(self.plan).value, "old")
            self.assertEqual(
                reader.lookup(self.plan | {"succeeded": False}).status, "unknown"
            )

    @patch("tape.recall.qwen")
    def test_status_question(self, model):
        game = Campaign()
        game.record(START, [])
        for a in ("unlock", "take key", "go well", "unlock"):
            play(game, a, a)
        reader = Reader(game, ACTIONS)
        model.return_value = (json.dumps(self.plan), 55)
        result = reader.ask("Was my first unlock attempt successful?")["answer"]
        self.assertEqual(result["turn"], 1)
        self.assertIs(result["value"], False)
        self.assertEqual(
            reader.ask("What did I type when I first successfully unlocked it?")[
                "answer"
            ]["turn"],
            4,
        )
        self.assertEqual(
            reader.ask("What was my first failed unlock?")["answer"]["turn"], 1
        )

    def test_v2_journal_and_legacy_campaign(self):
        with Journal(self.path) as game:
            game.db.executescript("DROP TABLE outcomes; PRAGMA user_version=2;")
        with Journal(self.path) as game:
            game.record(START, [])
            for action in ("unlock", "take key", "go well", "unlock"):
                play(game, action, action)
        with Journal(self.path) as game:
            self.assertFalse(game.outcome_index)
            reader = JournalReader(game, ACTIONS)
            self.assertEqual(reader.lookup(self.plan | {"succeeded": True}).turn, 4)
            self.assertEqual(reader.lookup(self.plan | {"succeeded": False}).turn, 1)
        old = Campaign()
        old.record(START, [{"action": "unlock", "player": "old", "outcome": "failed"}])
        reader = Reader(old, ACTIONS)
        self.assertEqual(reader.lookup(self.plan).value, "old")
        self.assertEqual(
            reader.lookup(self.plan | {"succeeded": False}).status, "unknown"
        )

    @patch("tape.recall.qwen")
    def test_entry_is_distinct_from_unlock(self, model):
        game = Campaign()
        game.record(START, [])
        for action in ("take key", "go well", "unlock", "look", "go vault"):
            play(game, action, action)
        reader = Reader(game, ACTIONS)
        model.return_value = (
            json.dumps(self.plan | {"field": "state.player.location", "offset": -1}),
            40,
        )
        answer = reader.ask(
            "Where was I before I first successfully entered the vault?"
        )["answer"]
        self.assertEqual(
            (answer["anchor"], answer["turn"], answer["value"]), (5, 4, "well")
        )
