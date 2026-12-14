from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.play import ACTIONS, INVENTORY_ITEMS, START, session
from tape.video_events import EventDirectory, VideoReader
from tape.video_memory import VideoBuffer, VideoJournal, VideoMemory


def state(count):
    s = deepcopy(START)
    s["inventory"] = {"potion": count} if count else {}
    return s


def reader(game):
    return VideoReader(
        game, ACTIONS, inventory_items=INVENTORY_ITEMS, locations=START["world"]
    )


class StateChangeTests(TestCase):
    def test_boundary_reopen_and_zero_crossings(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.hevc"
            with VideoJournal(path, indexed=True) as game:
                for i in range(64):
                    game.record(state(2 if i == 0 else 1), [])
            with VideoJournal(path, indexed=True) as game:
                game.record(state(0), [{"player": "  secret 🧭  "}, {"action": "loss"}])
                game.record(state(0), [])
                game.record(state(3), [])
                game.record(state(2), [])
            with VideoMemory(path) as game:
                r = reader(game)
                self.assertIsNotNone(r.directory.transitions)
                result = r.ask("When did I first run out of potions?")
                answer = result["answer"]
                self.assertEqual(answer["turn"], 64)
                self.assertEqual(
                    answer["value"],
                    {
                        "before": 1,
                        "after": 0,
                        "events": [{"player": "  secret 🧭  "}, {"action": "loss"}],
                    },
                )
                self.assertEqual(result["tokens"], 0)
                self.assertEqual(
                    r.trace("When did my potion count first decrease?")[0]["turn"], 1
                )
                self.assertEqual(
                    r.trace("When did I last start carrying potions?")[0]["turn"], 66
                )
                self.assertEqual(
                    r.trace("When did my potion count decrease?")[0]["status"],
                    "ambiguous",
                )
                self.assertEqual(
                    r.trace("When did my potion count second decrease?")[0]["turn"], 64
                )
                self.assertEqual(
                    r.trace("When did I first run out of elixirs?")[0]["status"],
                    "unknown",
                )
            with VideoBuffer.from_bytes(path.read_bytes()) as game:
                game.record(state(0), [])
                self.assertEqual(
                    reader(game).trace("When did I last run out of potions?")[0][
                        "turn"
                    ],
                    68,
                )

    def test_scanned_and_indexed_results_agree(self):
        with VideoBuffer() as game:
            game.event_directory = EventDirectory()
            for n in (0, 3, 1, 0, 0, 4, 0):
                game.record(state(n), [])
            r = reader(game)
            args = {"field": "state.inventory.potion", "change": "empty"}
            for index in (True, False):
                if not index:
                    game.event_directory = None
                for rank, expected in [("first", 3), ("last", 6), (2, 6)]:
                    self.assertEqual(r.fact(**args, occurrence=rank)["turn"], expected)
                self.assertEqual(r.fact(**args, since=3, through=3)["turn"], 3)
                self.assertEqual(
                    r.fact(**args, since=4, through=5)["status"], "unknown"
                )
                self.assertEqual(r.fact(**args)["status"], "ambiguous")
                with self.assertRaises(ValueError):
                    r.fact(**args, occurrence=True)

    def test_optional_directory_and_invalid_bounds(self):
        d = EventDirectory()
        d.add(0, state(2), [])
        d.add(1, state(0), [])
        minimal = d.encode(0)
        self.assertIsNone(EventDirectory.decode(d.encode(len(minimal)), 2).transitions)
        self.assertIsNotNone(EventDirectory.decode(d.encode(), 2).transitions)
        d.transitions[0] = (1, 2)
        with self.assertRaises(ValueError):
            EventDirectory.decode(d.encode(), 2)

    def test_trace_cli_model_only_receives_schema(self):
        with VideoBuffer() as game:
            game.record(state(2), [])
            game.record(state(1), [{"player": "hidden-123"}])
            with (
                patch(
                    "tape.fact_client.qwen_call",
                    return_value=(
                        "fact",
                        {
                            "field": "state.inventory.potion",
                            "change": "decrease",
                            "occurrence": "first",
                        },
                        82,
                    ),
                ) as model,
                patch(
                    "builtins.input",
                    side_effect=[
                        "/trace Which turn saw a reduction in my medicine?",
                        "/quit",
                    ],
                ),
                patch("builtins.print") as output,
            ):
                session(game, reader(game))
            self.assertNotIn("hidden-123", str(model.call_args))
            self.assertIn("2 → 1", str(output.call_args_list))
            self.assertIn("hidden-123", str(output.call_args_list))
