import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.campaign import Campaign
from tape.journal import Journal, JournalReader
from tape.play import ACTIONS, INVENTORY_ITEMS, START, play
from tape.recall import Reader


class InventoryTests(TestCase):
    def query(self, reader, field):
        return reader.lookup(
            {
                "field": "state.inventory" + field,
                "terms": [],
                "which": "current",
                "offset": 0,
            }
        )

    def test_inventory_defaults_are_explicit(self):
        game = Campaign()
        game.record(START, [])
        reader = Reader(game, ACTIONS, inventory_items=INVENTORY_ITEMS)
        self.assertEqual(self.query(reader, ".coin").value, 0)
        self.assertNotEqual(self.query(Reader(game, ACTIONS), ".coin").status, "ok")
        self.assertNotEqual(self.query(reader, ".diamond").status, "ok")
        for state in (
            {},
            {"inventory": None},
            {"inventory": {"key": True}},
            {"inventory": {"key": -1}},
        ):
            game.record(state, [])
            self.assertEqual(self.query(reader, ".coin").status, "unknown")
            self.assertEqual(self.query(reader, "").status, "unknown")

    @patch("tape.recall.qwen")
    def test_numbered_and_unknown(self, model):
        game = Campaign()
        game.record(START, [])
        play(game, "take key", "take key")
        reader = Reader(game, ACTIONS, inventory_items=INVENTORY_ITEMS)
        for turn in (0, 1):
            response = reader.ask(f"How many keys were in my bag at turn {turn}?")
            self.assertEqual(response["answer"]["value"], turn)
            self.assertEqual(response["tokens"], 0)
        self.assertEqual(
            reader.ask("How many diamonds did I have on turn 1?")["answer"]["status"],
            "unknown",
        )
        model.assert_not_called()

    @patch("tape.recall.qwen")
    def test_coin_is_not_gold(self, model):
        game = Campaign()
        game.record(START, [])
        for a in ("go well", "take coin", "drop coin"):
            play(game, a, a)
        reader = Reader(game, ACTIONS, inventory_items=INVENTORY_ITEMS)
        model.return_value = (
            json.dumps(
                {
                    "field": "state.player.gold",
                    "which": "first",
                    "terms": ["take coin"],
                    "offset": 0,
                }
            ),
            77,
        )
        result = reader.ask("How many coins did I carry after I first took the coin?")
        self.assertEqual(result["plan"]["field"], "state.inventory.coin")
        self.assertEqual(result["answer"]["turn"], 2)
        self.assertEqual(result["answer"]["value"], 1)
        self.assertEqual(
            reader.ask("How many gold pieces did I have after I first took the coin?")[
                "answer"
            ]["value"],
            8,
        )

    def test_bag_across_archive_blocks(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "game"
            with Journal(path, interval=2) as game:
                game.record(START, [])
                for a in ("take key", "go well", "unlock", "drink", "look"):
                    play(game, a, a)
            with Journal(path) as game:
                reader = JournalReader(game, ACTIONS, inventory_items=INVENTORY_ITEMS)
                self.assertEqual(self.query(reader, "").value, {})
                self.assertEqual(game.recall(5)[0]["inventory"], {"potion": 0})
                plan = {
                    "field": "state.inventory",
                    "which": "unique",
                    "terms": ["unlock"],
                    "offset": -1,
                }
                result = reader.lookup(plan)
                self.assertEqual(result.value, {"key": 1, "potion": 1})
                result.value.clear()
                self.assertEqual(
                    reader.lookup(plan | {"offset": 0}).value, {"potion": 1}
                )
                self.assertEqual(reader.lookup(plan).value, {"key": 1, "potion": 1})
                self.assertEqual(game.blocks_read, 2)

    @patch("tape.recall.qwen")
    def test_result_is_distinct_from_command(self, model):
        game = Campaign()
        game.record(START, [])
        outcome = play(game, "try the door", "unlock")
        reader = Reader(game, ACTIONS, inventory_items=INVENTORY_ITEMS)
        model.return_value = (
            json.dumps(
                {
                    "field": "event.action",
                    "terms": ["unlock"],
                    "which": "unique",
                    "offset": 0,
                }
            ),
            39,
        )
        self.assertEqual(
            reader.ask("What happened when I tried to unlock the vault?")["answer"][
                "value"
            ],
            outcome,
        )
        self.assertEqual(
            reader.ask("Which command did I use to open the vault?")["answer"]["value"],
            "unlock",
        )
