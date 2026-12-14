import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.play import ACTIONS, INVENTORY_ITEMS, START, session
from tape.video_background import BackgroundVideo
from tape.video_events import EventDirectory, VideoReader
from tape.video_memory import VideoMemory

FIELD = "state.inventory.potion"


def state(n):
    return dict(START, inventory={"potion": n} if n else {})


def reader(game):
    return VideoReader(game, ACTIONS, inventory_items=INVENTORY_ITEMS)


class VideoIntervals(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "span.hevc"

    def test_scan_matches_index_on_every_turn(self):
        counts = [0] * 64 + [1] * 64 + [3] * 63 + [0, 1, 0, 4, 2, 3]
        with BackgroundVideo(self.path) as game:
            for i, count in enumerate(counts):
                game.record(state(count), [{"id": i}])
        with VideoMemory(self.path) as game:
            r = reader(game)
            masks = game.event_directory.masks
            self.assertTrue(masks)
            for held in (True, False):
                values = [n > 0 for n in counts] if held else counts
                for i, n in enumerate(values):
                    left = right = i
                    while left and values[left - 1] == n:
                        left -= 1
                    while right < len(values) - 1 and values[right + 1] == n:
                        right += 1
                    for selected in (masks, []):
                        game.event_directory.masks = selected
                        span = r.fact(
                            field=FIELD, turn=i, span="possession" if held else True
                        )["span"]
                        self.assertEqual(
                            (span["start"], span["end"], span["turns"]),
                            (left, right, right - left + 1),
                        )
                        self.assertEqual(span["ongoing"], right == len(values) - 1)
                        if left:
                            self.assertEqual(span["entered"]["events"], [{"id": left}])
                        if not span["ongoing"]:
                            self.assertEqual(
                                span["exited"]["events"], [{"id": right + 1}]
                            )

    def test_live_reopen_action_and_change(self):
        with BackgroundVideo(self.path) as game:
            game.record(state(0), [])
            game.record(state(2), [{"action": "buy potion", "succeeded": True}])
            game.record(state(1), [{"action": "drink", "succeeded": True}])
            args = {"field": FIELD, "span": "possession"}
            a = reader(game).fact(**args, action="drink", occurrence="first")["span"]
            self.assertTrue(a["ongoing"])
            self.assertEqual(a["turns"], 2)
        with BackgroundVideo(self.path) as game:
            game.record(state(0), [{"action": "drink", "succeeded": True}])
            r = reader(game)
            span = r.fact(**args, change="increase", occurrence=1)["span"]
            self.assertEqual(span["exited"]["turn"], 3)
            span["exited"]["events"].clear()
            self.assertEqual(
                r.fact(**args, turn=1)["span"]["exited"]["events"][0]["action"], "drink"
            )
            self.assertFalse(r.fact(**args)["span"]["held"])
            for invalid in (
                {"span": 1},
                {"turn": 0, "action": "drink"},
                {"action": "drink", "occurrence": "current"},
                {"field": "state.player.hp"},
            ):
                with self.assertRaises(ValueError):
                    r.fact(**(args | invalid))

    def test_cli_and_schema(self):
        with BackgroundVideo(self.path) as game:
            game.record(state(2), [{"player": "secret"}])
            game.record(state(1), [])
            with (
                patch(
                    "tape.fact_client.qwen_call",
                    return_value=("fact", {"field": FIELD}, 1),
                ) as model,
                patch(
                    "builtins.input",
                    side_effect=[
                        "/held Was I carrying potions on turn 1?",
                        "/span How long was my potion count unchanged around turn 1?",
                        "/quit",
                    ],
                ),
                patch("builtins.print") as output,
            ):
                session(game, reader(game))
            self.assertNotIn("secret", str(model.call_args_list))
            self.assertIn("Turns 0–1", str(output.call_args_list))
            self.assertIn("Turns 1–1", str(output.call_args_list))

    def test_partial_directory_does_not_invent_masks(self):
        index = EventDirectory()
        for i in range(66):
            index.add(i, state(int(i == 64)), [])
        size = len(index.encode())
        for limit in range(size - 80, size + 1):
            data = index.encode(limit)
            self.assertLessEqual(len(data), limit)
            restored = EventDirectory.decode(data, 66)
            self.assertEqual(restored.masks, index.masks[: len(restored.masks)])
        data = json.loads(index.encode())
        data[-1][0] = "BA=="
        with self.assertRaises(ValueError):
            EventDirectory.decode(json.dumps(data).encode(), 66)
