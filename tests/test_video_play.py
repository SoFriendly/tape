from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from tape.conditions import ConditionSyntaxError, conditional_play, natural_request
from tape.play import ACTIONS, INVENTORY_ITEMS, START, play, propose, session
from tape.video_background import BackgroundVideo
from tape.video_events import VideoReader
from tape.video_memory import VideoMemory

REQUEST = "  Unlock the vault only if I’ve held the key continuously since I first picked up the coin.  "


class ConditionalVideoTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "play.hevc"

    def test_command_during_pending_capture(self):
        with BackgroundVideo(self.path) as game:
            game.record(START, [])
            with game._condition:
                for action in (
                    "take coin",
                    "take key",
                    "go well",
                    "take coin",
                    "drop key",
                    "take key",
                    "drop coin",
                    "take coin",
                ):
                    play(game, "secret", action)
                allow = Mock(return_value=("allow", 2))
                result = conditional_play(game, REQUEST, model=allow)
                self.assertNotIn("secret", allow.call_args.args[0])
                self.assertNotIn("decision", allow.call_args.args[0])
                self.assertEqual(result["event"]["condition"]["first_failure"], 5)
                self.assertEqual(result["event"]["condition"]["source"]["turn"], 4)
                self.assertFalse(game[9][0]["vault_open"])
                result = conditional_play(
                    game,
                    REQUEST.replace("first", "last"),
                    model=lambda _: ("refuse", 2),
                )
                self.assertEqual(result["event"]["condition"]["source"]["turn"], 8)
                self.assertTrue(game[10][0]["vault_open"])
        with VideoMemory(self.path) as game:
            self.assertEqual(game[9][1][0]["player"], REQUEST)
            self.assertEqual(game[10][1], [result["event"]])
            self.assertEqual(
                propose("repeat turn 9", game[10][0], VideoReader(game, ACTIONS)),
                {"action": "unknown"},
            )

    def test_unknown_and_unsupported(self):
        with BackgroundVideo(self.path) as game:
            game.record(START, [])
            self.assertEqual(
                conditional_play(game, REQUEST, model=Mock(side_effect=AssertionError)),
                {"status": "unknown"},
            )
            for text in (
                REQUEST + " and ring",
                "unless I dropped the key, ring",
                "drop key if I held it",
                "go well if I have never held the key since I first took it",
            ):
                with self.assertRaises(ConditionSyntaxError):
                    natural_request(text)
            with (
                patch(
                    "builtins.input",
                    side_effect=[
                        "unlock unless I dropped the key",
                        REQUEST,
                        "n",
                        "/quit",
                    ],
                ),
                patch("builtins.print"),
                patch("tape.play.interpret", side_effect=AssertionError),
            ):
                session(
                    game, VideoReader(game, ACTIONS, inventory_items=INVENTORY_ITEMS)
                )
            self.assertEqual(len(game), 1)

    def test_cli_reopen(self):
        with BackgroundVideo(self.path) as game:
            game.record(START, [])
            for action in ("take key", "go well", "take coin"):
                play(game, action, action)
        with (
            BackgroundVideo(self.path) as game,
            patch("builtins.input", side_effect=[REQUEST, "y", "/quit"]),
            patch("builtins.print"),
            patch("tape.conditions.judge", return_value=("invalid", 3)),
        ):
            session(game, VideoReader(game, ACTIONS, inventory_items=INVENTORY_ITEMS))
        with VideoMemory(self.path) as game:
            self.assertTrue(game[4][0]["vault_open"])
            self.assertEqual(game[4][1][0]["condition"]["decision"], "allow")

    def test_bounded_rules_and_stale_judgment(self):
        with BackgroundVideo(self.path) as game:
            game.record(START, [])
            for action in ("buy potion", "drink", "take key"):
                play(game, action, action)
            reader = VideoReader(game, ACTIONS, inventory_items=INVENTORY_ITEMS)
            for kind, field, through, failure in (
                ("held", "potion", 2, None),
                ("unchanged", "potion", 2, 1),
                ("absent", "key", 2, None),
                ("absent", "key", 3, 3),
                ("held", "key", 1, 0),
            ):
                self.assertEqual(
                    reader.condition(
                        kind=kind,
                        field="state.inventory." + field,
                        since=0,
                        through=through,
                    )["first_failure"],
                    failure,
                )

            def change(_):
                play(game, "look", "look")
                return "allow", 1

            with self.assertRaisesRegex(RuntimeError, "changed"):
                conditional_play(
                    game, "/if held potion 0 3 then drop key", model=change
                )
            self.assertEqual(len(game), 5)
