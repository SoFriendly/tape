import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.campaign import Campaign, dump
from tape.deltas import field_changes
from tape.guards import GuardGrid
from tape.journal import Journal, JournalReader
from tape.play import ACTIONS, START, history_field, session


class FieldHistoryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "db"

    def test_projection_across_blocks_and_tail(self):
        values = [None, True, 1, 1.0, 0.0, -0.0, [], {"x": 0, "y": 1}, {"y": 1, "x": 0}]
        states = [{"a.b": {"": v, "other": i}} for i, v in enumerate(values)]
        states += [{}, {}, {}, {"a.b": {"": None}}]
        with Journal(self.path, interval=3, codec="zstd") as game:
            for i, state in enumerate(states):
                game.record(state, [{"i": i}, {"test": [i]}])
            rows = list(field_changes(game, ["a.b", ""]))
            self.assertEqual([r["turn"] for r in rows], [*range(8), 9, 12])
            self.assertEqual(
                dump([r["after"]["value"] for r in rows[:8]]), dump(values[:8])
            )
            self.assertEqual(rows[-2]["after"], {})
            self.assertEqual(rows[-1]["before"], {})
            self.assertEqual(rows[-1]["after"], {"value": None})
            self.assertEqual(list(field_changes(game, ["a.b", ""], 6, 9)), rows[7:9])
            rows[-1]["events"][1]["test"].clear()
            rows[6]["after"]["value"].append(1)
            self.assertEqual(game.recall(12)[1][1]["test"], [12])
            self.assertEqual(rows[7]["before"]["value"], [])

    def test_warm_partial_ranges_append_and_eviction(self):
        source = Campaign()
        with Journal(self.path, interval=3, codec="zstd", share_blocks=True) as game:

            def add(i):
                state = {"x": {"v": [i // 2], "other": i}} if i != 5 else {}
                events = [{"note": "é" + str(i), "list": [i]}]
                if i == 4:
                    events.append({"second": True})
                if i == 8:
                    events = []
                game.record(state, events)
                source.record(state, events)

            for i in range(4):
                add(i)
            game.warm_snapshots()
            for i in range(4, 11):
                add(i)
            path = ["x", "v"]
            expected = list(field_changes(source, path))
            actual = list(field_changes(game, path))
            self.assertEqual(actual, expected)
            self.assertEqual(game._snapshots.length, 9)
            actual[0]["events"][0]["list"].clear()
            actual[0]["after"]["value"].append(False)
            with patch.object(game, "_change_block", side_effect=AssertionError):
                for through in range(11):
                    for after in range(-1, through + 1):
                        self.assertEqual(
                            list(field_changes(game, path, after, through)),
                            [r for r in expected if after < r["turn"] <= through],
                        )
            game.clear_snapshots()
            self.assertEqual(list(field_changes(game, path)), expected)

    def test_warm_projection_across_many_distinct_states(self):
        with Journal(self.path, interval=128, codec="zstd") as game:
            for i in range(600):
                game.record({"leaf": i % 300, "v": -0.0 if i % 2 else 0.0}, [])
            game.flush()
            expected = dump(list(field_changes(game, ["v"])))
            game.warm_snapshots()
            self.assertEqual(dump(list(field_changes(game, ["v"]))), expected)
            self.assertEqual(list(field_changes(game, ["missing"])), [])

    def test_fallback_and_bounds(self):
        game = Campaign()
        game.record({"a": 2}, [])
        game.record({"a": 0}, [{"n": 1}])
        game.record({"a": 2}, [{"n": 2}])
        self.assertEqual([r["turn"] for r in field_changes(game, ["a"], 0, 2)], [1, 2])
        self.assertEqual(list(field_changes(game, ["a"], 2, 2)), [])
        for bounds in [(1, 0), (True, 2), (-2, 2), (0, 3)]:
            with self.assertRaises(ValueError):
                list(field_changes(game, ["a"], *bounds))
        for keys in ["a", [], [1]]:
            with self.assertRaises(TypeError):
                list(field_changes(game, keys))

    def test_command_filters_failures_and_does_not_advance(self):
        with GuardGrid(self.path, codec="zstd") as game:
            game.record(START, [])
            with (
                patch(
                    "builtins.input",
                    side_effect=[
                        "go well",
                        "take coin",
                        "take coin",
                        "drop coin",
                        "/history 0 4 inventory.coin",
                        "/quit",
                    ],
                ),
                patch("builtins.print") as output,
                patch("tape.play.qwen", side_effect=AssertionError),
            ):
                session(game, JournalReader(game, ACTIONS[:-1]))
            self.assertEqual(len(game), 5)
            evidence = [
                json.loads(c.args[0])
                for c in output.call_args_list
                if c.args and str(c.args[0]).startswith('{"turn":')
            ]
            self.assertEqual([r["turn"] for r in evidence], [2, 4])
            self.assertEqual(evidence[0]["events"][0]["player"], "take coin")
            self.assertEqual(evidence[1]["after"], {})

    def test_field_selection_is_constrained(self):
        with patch("tape.play.qwen", return_value=("event.player", 24)):
            self.assertEqual(history_field("my old commands"), (None, 24))
        with patch("tape.play.qwen", return_value=("player.gold", 20)):
            self.assertEqual(history_field("my currency"), ("player.gold", 20))
