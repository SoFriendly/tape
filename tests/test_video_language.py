from unittest import TestCase
from unittest.mock import Mock, patch

from tape.conditions import ConditionSyntaxError, conditional_play, natural_request
from tape.play import START, play, propose
from tape.video_memory import VideoBuffer

NEVER = "Ring the bell if I've never dropped the key since I first took the coin."
HELD = NEVER.replace("never dropped", "held")


def campaign(test, *actions):
    game = test.enterContext(VideoBuffer())
    game.record(START, [])
    for action in actions:
        play(game, action, action)
    return game


class LanguageTests(TestCase):
    def test_consumption_and_failed_drop(self):
        game = campaign(
            self,
            "take key",
            "go well",
            "take coin",
            "unlock",
            "drop key",
            "go vault",
            "take bell",
        )
        denied = conditional_play(game, HELD, model=lambda _: ("allow", 1))["event"]
        self.assertFalse(denied["succeeded"])
        self.assertEqual(denied["condition"]["first_failure"], 4)
        allowed = conditional_play(game, NEVER, model=lambda _: ("refuse", 1))["event"]
        self.assertTrue(allowed["succeeded"])
        self.assertEqual(allowed["condition"]["evidence"], {"successful_drops": 0})

    def test_count_in_range(self):
        game = campaign(
            self,
            "take key",
            "drop key",
            "take key",
            "go well",
            "take coin",
            "drop key",
            "take key",
            "drop key",
        )
        result = conditional_play(game, NEVER, model=lambda _: ("allow", 1))
        audit = result["event"]["condition"]
        self.assertEqual(audit["first_failure"], 6)
        self.assertEqual(audit["evidence"], {"successful_drops": 2})

    def test_ambiguous_anchor(self):
        game = campaign(self, "take key", "go well", "take coin")
        state, events = game.recall(3)
        game = self.enterContext(VideoBuffer())
        game.record(START, [])
        game.record(state, events + [{"action": "look", "succeeded": True}])
        self.assertEqual(
            conditional_play(game, NEVER, model=Mock(side_effect=AssertionError)),
            {"status": "unknown"},
        )

    def test_confirmation(self):
        self.assertIn(
            "never successfully dropped", natural_request(NEVER).confirmation()
        )
        for text in (
            HELD,
            "Don't ring the bell unless I've held the key since I first took the coin.",
            "Provided that I carried my key ever since I first took the coin, then ring.",
        ):
            self.assertEqual(
                natural_request(text), ("ring", "key", "first", "coin", "held")
            )

    @patch("tape.play.interpret", side_effect=AssertionError)
    def test_no_unconditional_fallback(self, _):
        for text in (
            "Unlock the vault, but only while I still have the key.",
            "Unlock on condition that I never lost the key.",
            "Assuming I haven't held the key since I first took the coin, ring.",
            "Ring unless I've held the key since I first took the coin.",
            HELD + " Then unlock.",
            HELD.replace("Ring the bell", "Unlock and ring"),
        ):
            with self.subTest(text=text):
                with self.assertRaises(ConditionSyntaxError):
                    natural_request(text)
                self.assertEqual(propose(text, START, None), {"action": "unknown"})
