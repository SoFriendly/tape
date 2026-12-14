from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.journal import Journal, JournalReader
from tape.play import ACTIONS, INVENTORY_ITEMS, START, play
from tape.visual_game import visual_game


class RelativeTests(TestCase):
    def populate(self, game):
        game.record(START, [])
        for action in (
            "take key",
            "take key",
            "go well",
            "unlock",
            "drink",
            "go vault",
        ):
            play(game, "original " + action, action)

    def check_answers(self, reader):
        with patch("tape.recall.qwen") as route:

            def ask(q):
                return reader.ask(q)["answer"]

            self.assertEqual(
                ask("What command did I enter 2 turns after turn 1?")["value"],
                "go well",
            )
            self.assertEqual(
                ask("What did I type 2 turns after turn 1?")["value"],
                "original go well",
            )
            self.assertEqual(
                ask("Which items were at the inn two turns before turn 2?")["value"],
                ["key"],
            )
            for q in [
                "Where was I 3 turns before turn 1?",
                "Where was I 2 turns after turn 6?",
                "Where was I 2 turns before turn 7?",
            ]:
                self.assertEqual(ask(q)["status"], "unknown")
            for distance in [
                "one turns",
                "-2 turns",
                "1.5 turns",
                "2 turn",
                "twenty two turns",
                "1,00 turns",
                "0 turns",
            ]:
                self.assertEqual(
                    ask(f"Where was I {distance} after turn 1?")["status"], "invalid"
                )
            self.assertEqual(
                ask("Where was I 2 turns before turn 3 and turn 4?")["status"],
                "invalid",
            )
            route.assert_not_called()
            route.return_value = ("take key", 11)
            hit = ask(
                "Where was I 2 turns after my first failed attempt to take the key?"
            )
            self.assertEqual((hit["anchor"], hit["turn"], hit["value"]), (2, 4, "well"))
            self.assertEqual(
                ask(
                    "What was in my bag 2 turns after my last successful attempt to take the key?"
                )["value"],
                {"key": 1, "potion": 1},
            )
            self.assertEqual(
                ask(
                    "What was my HP 2 turns after the second time I failed to take the key?"
                )["status"],
                "unknown",
            )
            route.return_value = ("drink", 13)
            hit = ask("What was my health one turn after my first drink?")
            self.assertEqual((hit["anchor"], hit["turn"], hit["value"]), (5, 6, 10))
            self.assertEqual(
                ask(
                    "How many potions did I have 2 turns before the first time I drank?"
                )["value"],
                1,
            )
            self.assertNotIn("original", route.call_args.args[0])

    def test_reopen(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "journal"
            with Journal(path, interval=2) as game:
                self.populate(game)
            with Journal(path) as game:
                self.check_answers(
                    JournalReader(game, ACTIONS[:-1], inventory_items=INVENTORY_ITEMS)
                )
            path = Path(folder) / "visual"
            with visual_game(path) as game:
                self.populate(game)
            with visual_game(path) as game:
                self.check_answers(game.reader)
