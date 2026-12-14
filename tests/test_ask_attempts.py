import io
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.campaign import Campaign
from tape.journal import Journal, JournalReader
from tape.play import ACTIONS, INVENTORY_ITEMS, START, play, session
from tape.recall import Reader
from tape.visual_game import visual_game


def record(game):
    game.record(START, [])
    for action in ("unlock", "take key", "unlock", "go well", "unlock", "unlock"):
        play(game, "PRIVATE PLAYER TEXT", action)


class AskAttempts(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "game.db"

    def check(self, reader):
        with patch("tape.recall.qwen", return_value=("unlock", 101)) as model:
            for text, n in (
                ("How many times did I try to unlock without the key?", 2),
                ("How often did I unlock while at the well?", 2),
                ("How often did I unlock while the vault was locked?", 3),
                ("How often did I unlock when the vault was open?", 1),
                (
                    "How often did I unlock with a key at the well while the vault was locked?",
                    1,
                ),
                ("How often did I unlock at the well without a key?", 1),
                ("How many failed unlock attempts did I make while carrying a key?", 1),
                ("How often did I successfully unlock with a key on turn 5?", 1),
                (
                    "How often did I try to unlock when I wasn’t holding the key after turn 1?",
                    1,
                ),
                ("How often did I try to unlock with no keys left before turn 6?", 1),
                ("How often did I unlock when I had the key between turns 3 and 5?", 2),
                ("How many attempts to unlock with a key in my bag since turn 6?", 0),
            ):
                result = reader.ask(text)
                self.assertEqual(result["answer"]["value"], n, text)
                self.assertEqual(result["tokens"], 101)
                prompt = model.call_args.args[0]
                self.assertNotIn("PRIVATE PLAYER TEXT", prompt)
                self.assertNotIn("while carrying", prompt)
            self.assertEqual(
                reader.ask("How often did I unlock without a key through turn 7?")[
                    "answer"
                ]["status"],
                "unknown",
            )
            model.reset_mock()
            for part in (
                "with a diamond",
                "without a coin and a key",
                "without a key with a potion",
                "while at the forest",
                "while holding a key before turn 3 and after turn 1",
            ):
                self.assertEqual(
                    reader.ask("How often did I unlock " + part + "?")["answer"][
                        "status"
                    ],
                    "invalid",
                    part,
                )
            model.assert_not_called()

    def test_backends(self):
        game = Campaign()
        record(game)
        self.check(
            Reader(
                game,
                ACTIONS[:-1],
                inventory_items=INVENTORY_ITEMS,
                locations=START["world"],
            )
        )
        with Journal(self.path) as journal:
            record(journal)
        with Journal(self.path) as journal:
            self.check(
                JournalReader(
                    journal,
                    ACTIONS[:-1],
                    inventory_items=INVENTORY_ITEMS,
                    locations=START["world"],
                )
            )
        with visual_game(self.path.with_suffix(".visual")) as visual:
            record(visual)
            self.check(visual.reader)

    def test_raw_questions_never_become_actions(self):
        with visual_game(self.path) as game:
            record(game)
            out = io.StringIO()
            with (
                patch(
                    "builtins.input",
                    side_effect=[
                        "How often did I unlock without a key?",
                        "/ask How many failed unlock attempts did I make with a key?",
                        "How often did I unlock while at the forest?",
                        "/count How often did I unlock with a key at the well when the vault was locked?",
                        "/quit",
                    ],
                ),
                patch("tape.recall.qwen", return_value=("unlock", 101)),
                patch("tape.play.propose") as propose,
                redirect_stdout(out),
            ):
                session(game, game.reader)
            propose.assert_not_called()
            self.assertEqual(len(game), 7)
            self.assertIn("Turns 0–6 • 2 matching attempts", out.getvalue())
            self.assertIn("event.count = 1", out.getvalue())
            self.assertIn("Lookup invalid", out.getvalue())
            self.assertIn("1 matching attempt", out.getvalue())
            self.assertIn('"before_vault_open":false', out.getvalue())

    def test_move_and_pickup_on_same_turn(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            moved = {
                **START,
                "player": {**START["player"], "location": "vault"},
                "inventory": {"key": 1},
                "vault_open": True,
            }
            game.record(
                moved, [{"action": "go vault", "succeeded": True, "outcome": "arrived"}]
            )
            play(game, "inspect", "look")
        with visual_game(self.path, read_only=True, through=1) as game:
            query = game.reader.fact
            hit = query(
                field="state.player.location",
                action="go vault",
                before_location="inn",
                before_absent="key",
                before_vault_open=False,
            )
            self.assertEqual(hit["value"], "vault")
            args = {
                "field": "event.count",
                "action": "look",
                "before_location": "vault",
                "before_held": "key",
                "before_vault_open": True,
            }
            self.assertEqual(query(**args)["value"], 0)
            game.advance()
            self.assertEqual(query(**args)["value"], 1)
            self.assertEqual(query(**{**args, "before_location": "well"})["value"], 0)
            self.assertEqual(query(**{**args, "before_vault_open": False})["value"], 0)
            for bad in (
                {"before_location": "forest"},
                {"before_vault_open": 1},
                {"before_location": "inn", "action": None},
            ):
                with self.assertRaises(ValueError):
                    query(**{**args, **bad})

    def test_move_hints_and_legacy_fallback(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            for action in ("go well", "look", "go inn", "look", "go well", "look"):
                play(game, action, action)
        with visual_game(self.path, read_only=True) as game:
            reader = game.reader
            with patch.object(
                game, "recall", side_effect=AssertionError("unexpected read")
            ):
                self.assertEqual(reader.count("look", before_location="well").value, 2)
            reader._changes.locations[:] = bytes(len(reader._changes.locations))
            self.assertEqual(reader.count("look", before_location="inn").value, 1)
            self.assertEqual(
                reader.fact(
                    field="event.action",
                    action="look",
                    before_location="well",
                    occurrence=2,
                )["turn"],
                6,
            )

    def test_unavailable_pre_action_state(self):
        game = Campaign()
        game.record(START, [{"action": "unlock"}])
        game.record(START, [{"action": "look"}, {"action": "unlock"}])
        reader = Reader(
            game,
            ACTIONS[:-1],
            inventory_items=INVENTORY_ITEMS,
            locations=START["world"],
        )
        for turn in (0, 1):
            self.assertEqual(
                reader.count(
                    "unlock", since=turn, through=turn, before_absent="key"
                ).status,
                "unknown",
            )
        self.assertEqual(
            reader.count("unlock", before_absent="key", before_held="coin").status,
            "invalid",
        )
