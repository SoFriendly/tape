import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tape.bell_pages import BellPages, BellReader
from tape.play import ACTIONS, INVENTORY_ITEMS, START, Campaign, play, propose
from tape.recall import Reader


class BellTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "bell.db"

    def game(self):
        return BellPages(self.path, codec="seek")

    def test_complete_history(self):
        oracle = Campaign()
        with self.game() as game:
            for g in (game, oracle):
                g.record(START, [])
                for a in [
                    "drop key",
                    "promise",
                    "take key",
                    "go well",
                    "drop key",
                    "take key",
                    "unlock",
                    "go vault",
                    "take bell",
                    "ring",
                ] + ["look"] * 320:
                    play(g, "  ☾ " + a + "  ", a)
        with self.game() as game:
            reader = BellReader(game, ACTIONS[:-1])
            with patch("tape.play.qwen", return_value=("drop key", 5)):
                result = propose(
                    "Return to where I first dropped the key",
                    game.recall(len(game) - 1)[0],
                    reader,
                )
            self.assertEqual((result["action"], result["source_turn"]), ("go well", 5))
            self.assertEqual(game.archive.page.cache_info().misses, 2)
            self.assertEqual(list(game), oracle.rows)
            self.assertRaises(IndexError, game.recall, -1)

    def test_across_page_boundary(self):
        with self.game() as game:
            game.record(START, [])
            for action in ["take key", "drop key", "take key", "go well"]:
                play(game, action, action)
        with self.game() as game:
            play(game, "drop key", "drop key")
            reader = BellReader(game, ACTIONS[:-1])
            for which, expected in [
                ("first", 2),
                ("second", 5),
                ("last", 5),
                ("unique", None),
            ]:
                result = reader.lookup(
                    {
                        "field": "state.player.location",
                        "terms": ["drop key"],
                        "offset": 0,
                        "which": which,
                        "succeeded": True,
                    }
                )
                self.assertEqual(
                    result.status, "ambiguous" if expected is None else "ok"
                )
                self.assertEqual(result.turn, expected)

    def test_index_matches_full_history(self):
        oracle = Campaign()
        with self.game() as game:
            for g in (game, oracle):
                g.record(START, [])
                for a in [
                    "drop key",
                    "take key",
                    "go well",
                    "drop key",
                    "take key",
                    "unlock",
                    "take coin",
                    "drop coin",
                    "go inn",
                    "buy potion",
                    "drink",
                ] * 13:
                    play(g, "moonlight " + a, a)
            opts = {"inventory_items": INVENTORY_ITEMS, "locations": START["world"]}
            ref = Reader(oracle, ACTIONS[:-1], **opts)
            reader = BellReader(game, ACTIONS[:-1], **opts)
            game.archive.page.cache_clear()
            self.assertEqual(
                reader.count("take coin", succeeded=True),
                ref.count("take coin", succeeded=True),
            )
            self.assertEqual(game.archive.page.cache_info().misses, 0)
            for action in ACTIONS[:-1]:
                for succeeded in (True, False, None):
                    for which in ("unique", "first", "second", "last", 3, 13, 14):
                        plan = {
                            "field": "state.inventory.key",
                            "terms": [action],
                            "which": which,
                            "offset": -1,
                        }
                        if succeeded is not None:
                            plan["succeeded"] = succeeded
                        self.assertEqual(reader.lookup(plan), ref.lookup(plan), plan)
                    for filters in (
                        {},
                        {"before_held": "key"},
                        {"before_absent": "coin", "before_location": "well"},
                        {"before_vault_open": False},
                    ):
                        opts = {
                            "since": 2,
                            "through": 137,
                            "succeeded": succeeded,
                            **filters,
                        }
                        self.assertEqual(
                            reader.count(action, **opts),
                            ref.count(action, **opts),
                            (action, opts),
                        )
            self.assertFalse(reader.index)
            query = {
                "terms": ["moonlight"],
                "field": "event.player",
                "which": "last",
                "offset": 0,
            }
            self.assertEqual(reader.lookup(query), ref.lookup(query))
            for g in (game, oracle):
                play(g, "moonlight fades", "look")
            self.assertEqual(reader.lookup(query), ref.lookup(query))

    def test_relative_offsets_from_unranked_actions(self):
        with self.game() as game:
            game.record(START, [])
            for action in (
                "promise",
                "drop key",
                "take key",
                "go well",
                "drop key",
                "take key",
                "go well",
                "unlock",
                "go vault",
                "take bell",
                "ring",
            ):
                play(game, action, action)
        with (
            self.game() as game,
            patch("tape.recall.qwen", return_value=("**ring**", 143)) as model,
        ):
            reader = BellReader(game, ACTIONS[:-1], inventory_items=INVENTORY_ITEMS)
            for question, expected in [
                ("Where was I one turn before I rang the bell?", (11, -1, 10, "vault")),
                (
                    "How many keys did I have two turns after I failed to drop the key?",
                    (2, 2, 4, 1),
                ),
            ]:
                result = reader.ask(question)
                answer = result["answer"]
                self.assertEqual(answer["status"], "ok")
                self.assertEqual(
                    (
                        answer["anchor"],
                        result["plan"]["offset"],
                        answer["turn"],
                        answer["value"],
                    ),
                    expected,
                )
            model.assert_not_called()
            self.assertIs(result["plan"]["succeeded"], False)

    def test_relative_action_requires_unique_anchor(self):
        with self.game() as game, patch("tape.recall.qwen", return_value=("drink", 1)):
            game.record(START, [])
            reader = BellReader(game, ACTIONS[:-1])
            question = "Where was I one turn before I drank a potion?"
            self.assertEqual(reader.ask(question)["answer"]["status"], "unknown")
            play(game, "drink", "drink")
            answer = reader.ask(question)["answer"]
            self.assertEqual(
                (answer["turn"], answer["anchor"], answer["value"]), (0, 1, "inn")
            )
            play(game, "drink", "drink")
            self.assertEqual(reader.ask(question)["answer"]["status"], "ambiguous")
            failed = reader.ask(
                "Where was I one turn before I failed to drink a potion?"
            )["answer"]
            self.assertEqual((failed["turn"], failed["anchor"]), (1, 2))

    def test_quote_index_mixed_pages_and_live_tail(self):
        with self.game() as game:
            game.record(START, [])
            play(game, "My CAFÉ token", "look")
        with BellPages(self.path, codec="seek", word_index=True) as game:
            for _ in range(128):
                play(game, "The token for the café", "look")
            play(game, "my café   token.", "go well")
        with (
            self.game() as game,
            patch("tape.bell_pages.qwen", side_effect=AssertionError),
        ):
            reader = BellReader(game, ACTIONS[:-1])
            answer = reader.ask('Where was I when I last mentioned "café token"?')[
                "answer"
            ]
            self.assertEqual((answer["turn"], answer["value"]), (130, "well"))
            self.assertEqual(game.archive.page.cache_info().misses, 1)
            self.assertEqual(
                reader.ask('When did I mention "café token"?')["answer"]["status"],
                "ambiguous",
            )
            play(game, "new café token!", "go inn")
            self.assertEqual(
                reader.ask('How many times did I mention "café token"?')["answer"][
                    "value"
                ],
                3,
            )
            self.assertEqual(
                reader.ask('When did I last mention "café token"?')["answer"]["value"],
                131,
            )
            self.assertEqual(
                reader.ask('When did I mention "you are at the inn"?')["answer"][
                    "status"
                ],
                "unknown",
            )

    def test_word_collisions_do_not_invent_evidence(self):
        with patch("tape.bell_pages._fingerprint", return_value=7):
            with BellPages(self.path, codec="seek", word_index=True) as game:
                game.record(START, [])
                play(game, "old chapel", "look")
                play(game, "chapel old", "look")
            with self.game() as game:
                reader = BellReader(game)
                self.assertEqual(
                    reader.ask('When did I mention "old chapel"?')["answer"]["turn"], 1
                )
                self.assertEqual(
                    reader.ask('When did I mention "new chapel"?')["answer"]["status"],
                    "unknown",
                )
                with game.db:
                    game.db.execute("UPDATE bell_words SET data=x'00'")
        self.assertRaises(ValueError, self.game)

    def test_failed_seal(self):
        with self.assertRaises(OSError), self.game() as game:
            game.record(START, [])
            for _ in range(62):
                play(game, "look", "look")
            with patch.object(game.archive, "append", side_effect=OSError):
                play(game, "drink", "drink")
        with self.game() as game:
            self.assertEqual(len(game), 63)
            self.assertEqual(game.recall(62)[0], START)
            play(game, "drink", "drink")
            self.assertEqual(game.archive.last, 64)

    def test_stale_session(self):
        with self.game() as game:
            game.record(START, [])
            with self.assertRaises(RuntimeError), self.game() as other:
                play(game, "look", "look")
                play(other, "drink", "drink")

    def test_corrupt_tail(self):
        with self.assertRaises(ZeroDivisionError), self.game() as game:
            game.record(START, [])
            with game.db:
                game.db.execute("UPDATE bell_pending SET raw=x'00'")
            raise ZeroDivisionError
        self.assertRaises(ValueError, self.game)
