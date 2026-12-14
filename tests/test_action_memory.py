"""History-based proposals must use verified commands and current game rules."""

from contextlib import redirect_stdout
from io import StringIO
from unittest import TestCase
from unittest.mock import patch

from tape.campaign import Campaign
from tape.play import ACTIONS, START, play, propose, session
from tape.recall import Reader


class ActionMemoryTests(TestCase):
    def setUp(self):
        self.game = Campaign()
        self.game.record(START, [])
        self.reader = Reader(self.game, ACTIONS[:-1])

    def command(self, text):
        return propose(text, self.game.rows[-1][0], self.reader)

    @patch("tape.play.qwen", return_value=("drop coin", 120))
    def test_repeated_transfers(self, model):
        for a in (
            "go well",
            "take coin",
            "drop coin",
            "take coin",
            "go inn",
            "drop coin",
            "go well",
            "drop coin",
        ):
            play(self.game, a, a)
        for which, expected, turn in [
            ("first", "go well", 3),
            ("last", "go inn", 6),
            ("second", "go inn", 6),
        ]:
            result = self.command(f"Go back to where I {which} dropped the coin.")
            self.assertEqual(
                (result["action"], result["source_turn"]), (expected, turn)
            )
        self.assertEqual(
            self.command("Return to where I dropped my coin.")["action"], "unknown"
        )
        self.assertEqual(
            self.command("Return to where I last dropped the key.")["action"], "unknown"
        )
        self.assertEqual(len(self.game.rows), 9)
        self.assertNotIn('"location"', model.call_args.args[0])

    @patch("tape.play.qwen", side_effect=AssertionError)
    def test_decline_and_confirm(self, _):
        play(self.game, "pick up the key", "take key")
        text = "Repeat the action I took on turn 1."
        output = StringIO()
        with (
            patch("builtins.input", side_effect=[text, "n", text, "y", "/quit"]),
            redirect_stdout(output),
        ):
            session(self.game, self.reader)
        self.assertEqual(len(self.game.rows), 3)
        self.assertEqual(self.game.rows[1][0], self.game.rows[2][0])
        event = self.game.rows[2][1][0]
        self.assertIs(event["succeeded"], False)
        self.assertEqual(event["action"], "take key")
        self.assertEqual((event["source_turn"], event["source_event"]), (1, 0))
        self.assertEqual(output.getvalue().count("Turn 1 • take key"), 2)

    @patch("tape.play.qwen", side_effect=AssertionError)
    def test_refuse_incomplete_or_ambiguous(self, _):
        self.game.record(START, [{"action": "look"}, {"action": "drink"}])
        self.game.record(START, [{"action": "invented"}])
        for request in (
            "Repeat turn 0",
            "Repeat turn 1",
            "Repeat turn 2",
            "Do what I did on tick 999 again",
            "Repeat turn 1 and ring the bell",
            "Go to where I dropped the key and drink",
            "Return to where I didn't drop the key",
            "Repeat turn 1,2",
        ):
            self.assertEqual(self.command(request)["action"], "unknown")
        with self.assertRaises(ValueError):
            play(self.game, "request", "look", source=(0, 0))
        self.assertEqual(len(self.game.rows), 3)

    @patch("tape.play.qwen", return_value=("drink", 10))
    def test_ordinary_request(self, _):
        self.assertEqual(self.command("Use my potion.")["action"], "drink")
        self.assertEqual(len(self.game.rows), 1)
