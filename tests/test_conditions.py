import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tape.conditions import ConditionSyntaxError, conditional_play, parse
from tape.play import START, play, propose, session
from tape.visual_game import visual_game


class HistoryConditions(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "history.db"

    def test_interruption_overrules_model_and_survives_reopen(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            for action in ("take key", "drop key", "take key"):
                play(game, "untrusted narration", action)
            model = Mock(return_value=("allow", 42))
            request = "/if held key 1 3 then drop key"
            result = conditional_play(game, request, model=model)
            event = result["event"]
            self.assertFalse(event["succeeded"])
            self.assertEqual(event["condition"]["first_failure"], 2)
            self.assertEqual(event["condition"]["decision"], "refuse")
            self.assertEqual(event["condition"]["model"], "allow")
            self.assertEqual(game.recall(3)[0], game.recall(4)[0])
            prompt = model.call_args.args[0]
            self.assertNotIn("untrusted narration", prompt)
            self.assertNotIn("first_failure", prompt)
            self.assertNotIn("decision", prompt)
            self.assertNotIn("drop key", prompt)
        with visual_game(self.path, read_only=True) as game:
            self.assertEqual(game.recall(4)[1], [event])
            self.assertEqual(
                propose("repeat turn 4", game.recall(4)[0], game.reader),
                {"action": "unknown"},
            )
            with self.assertRaises(PermissionError):
                conditional_play(game, request, model=model)

    def test_continuous_holding_and_ordinary_legality(self):
        model = Mock(return_value=("refuse", 1))
        with visual_game(self.path) as game:
            game.record(START, [])
            play(game, "buy", "buy potion")
            play(game, "drink", "drink")
            # Counts 1, 2 and 1. Presence persists while equality fails.
            out = conditional_play(
                game,
                "/if unchanged state.inventory.potion 0 2 then take key",
                model=model,
            )
            self.assertEqual(out["event"]["condition"]["first_failure"], 1)
            out = conditional_play(
                game, "/if held potion 0 2 then take key", model=model
            )
            self.assertTrue(out["event"]["succeeded"])
            self.assertEqual(out["event"]["condition"]["decision"], "allow")
            out = conditional_play(
                game, "/if absent key 0 3 then take key", model=model
            )
            self.assertEqual(out["event"]["condition"]["decision"], "allow")
            self.assertFalse(out["event"]["succeeded"])
            out = conditional_play(
                game, "/if absent key 4 4 then drop key", model=model
            )
            self.assertEqual(out["event"]["condition"]["first_failure"], 4)
            self.assertFalse(out["event"]["succeeded"])
            self.assertEqual(game.recall(6)[0]["inventory"]["key"], 1)

    def test_missing_or_invalid_history_does_not_execute(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            model = Mock(side_effect=AssertionError)
            self.assertEqual(
                conditional_play(game, "/if held key 0 1 then ring", model=model),
                {"status": "unknown"},
            )
            for text in (
                "/if unchanged state.nope 0 0 then look",
                "/if held gold 0 0 then look",
                "/if held key 2 1 then look",
                "/if held coin 0 0 then drink and ring",
            ):
                with self.assertRaises(ConditionSyntaxError):
                    parse(text)
            with (
                patch("builtins.input", side_effect=["ring if I had a coin", "/quit"]),
                patch("tape.play.interpret", side_effect=AssertionError),
                redirect_stdout(io.StringIO()),
            ):
                session(game, game.reader)
            self.assertEqual(len(game), 1)

    def test_turn_added_during_judgment(self):
        with visual_game(self.path) as game:
            game.record(START, [])

            def model(_):
                play(game, "inspect", "look")
                return "allow", 10

            with self.assertRaisesRegex(RuntimeError, "changed"):
                conditional_play(game, "/if absent key 0 0 then take key", model=model)
            self.assertEqual(len(game), 2)
            self.assertEqual(game.recall(1)[0], START)

    def test_cli_logs_auditable_denial_and_allowed_action(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            commands = [
                "/if held key 0 0 then take key",
                "/if absent key 0 1 then take key",
                "/if held key 0 55 then drop key",
                "/quit",
            ]
            output = io.StringIO()
            with (
                patch("builtins.input", side_effect=commands),
                patch("tape.conditions.judge", return_value=("invalid", 2)),
                redirect_stdout(output),
            ):
                session(game, game.reader)
            self.assertIn("Condition failed at turn 0", output.getvalue())
            self.assertIn("No turn added", output.getvalue())
            self.assertEqual(len(game), 3)
        with visual_game(self.path, read_only=True) as reader:
            self.assertEqual(reader.recall(1)[0], START)
            self.assertEqual(reader.recall(2)[0]["inventory"]["key"], 1)
            self.assertEqual(
                reader.reader.fact(
                    field="event.count", action="take key", succeeded=False
                )["value"],
                1,
            )
            self.assertEqual(
                reader.reader.fact(
                    field="event.count", action="take key", succeeded=True
                )["value"],
                1,
            )
            for turn, decision in ((1, "refuse"), (2, "allow")):
                event = reader.recall(turn)[1][0]
                self.assertEqual(event["player"], commands[turn - 1])
                self.assertEqual(event["condition"]["decision"], decision)
                self.assertEqual(event["condition"]["model"], "invalid")

    def test_count_encoding_and_fallback(self):
        from tape import change_pages

        with visual_game(self.path) as game:
            for count, keys in (
                (2, 0),
                (6, 0),
                (7, 0),
                (255, 0),
                (1, 2),
                (3, 3),
                (0, 0),
            ):
                game.record(dict(START, inventory={"potion": count, "key": keys}), [])
            masks = change_pages.read(game.tape, 0, len(game))
            self.assertEqual(
                (masks >> change_pages.COUNT_SHIFT).tolist(), [0, 7, 0, 0, 0, 4, 1]
            )
            for turn, count in enumerate([2, 6, 7, 255, 1, 3, 0]):
                result = game.reader.fact(
                    field="state.inventory.potion",
                    condition="held",
                    since=turn,
                    through=6,
                )
                self.assertEqual(result["evidence"]["count_at_start"], count)
                self.assertEqual(result["first_failure"], 6)
            self.assertEqual(
                game.reader.condition(
                    field="state.inventory.key", kind="absent", since=0, through=6
                )["first_failure"],
                4,
            )
            self.assertEqual(
                game.reader.condition(
                    field="state.inventory.key", kind="held", since=4, through=5
                )["evidence"]["count_at_start"],
                2,
            )

    def test_condition_limits_and_advance(self):
        field = "state.inventory.key"
        with visual_game(self.path) as writer:
            writer.record(START, [])
            for cmd in ("take key", "look", "drop key", "take key"):
                play(writer, cmd, cmd)
            with (
                visual_game(self.path, read_only=True, through=2) as view,
                patch.object(view, "recall", side_effect=AssertionError),
            ):
                read = view.reader.fact
                self.assertEqual(
                    read(field=field, condition="held", since=1, through=4),
                    {"status": "unknown"},
                )
                self.assertEqual(
                    read(field=field, condition="held", since=1, through=1)["decision"],
                    "allow",
                )
                self.assertEqual(view.reader._changes.next_turn, 2)
                view.advance()
                self.assertEqual(
                    read(field=field, condition="held", since=1, through=4)[
                        "first_failure"
                    ],
                    3,
                )
                self.assertEqual(
                    read(field=field, condition="held", since=1, through=2)["evidence"][
                        "run"
                    ]["end"],
                    2,
                )
                self.assertEqual(
                    read(field=field, condition="unchanged", since=2, through=3)[
                        "first_failure"
                    ],
                    3,
                )
                for args in (
                    {"turn": 1},
                    {"action": "look"},
                    {"since": False},
                    {"through": 0},
                    {"condition": "sometimes"},
                    {"span": True},
                    {"field": "state.player.hp"},
                    {"through": None},
                    {"change": "increase"},
                ):
                    with self.subTest(args=args), self.assertRaises(ValueError):
                        read(
                            **(
                                {
                                    "field": field,
                                    "condition": "held",
                                    "since": 1,
                                    "through": 2,
                                }
                                | args
                            )
                        )

    def test_older_masks_use_verified_counts_in_range(self):
        from tape import change_pages

        original = change_pages.mask

        def old(before, after):
            return original(before, after) & ((1 << change_pages.COUNT_SHIFT) - 1)

        with patch.object(change_pages, "mask", old), visual_game(self.path) as game:
            game.record(START, [])
            for cmd in ("take key", "look", "drop key", "take key"):
                play(game, cmd, cmd)
        with (
            visual_game(self.path, read_only=True) as view,
            patch.object(view, "recall", wraps=view.recall) as read,
        ):
            query = {
                "field": "state.inventory.key",
                "kind": "held",
                "since": 2,
                "through": 3,
            }
            self.assertEqual(view.reader.condition(**query)["first_failure"], 3)
            self.assertEqual([call.args[0] for call in read.call_args_list], [2, 3])
            read.reset_mock()
            self.assertEqual(view.reader.condition(**query)["first_failure"], 3)
            read.assert_not_called()
