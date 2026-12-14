import json
from unittest import TestCase
from unittest.mock import patch

from tape.play import ACTIONS, START, play, session
from tape.video_events import VideoReader
from tape.video_memory import VideoBuffer


class StateReplayTests(TestCase):
    def test_multi_turn_does_not_drop_arguments(self):
        with VideoBuffer() as writer:
            writer.record(START, [])
            play(writer, "  try taking it 🧭  ", "take coin")
            play(writer, "travel", "go well")
            play(writer, "try it again", "take coin")
            rows = list(writer)
            data = b"".join(writer.snapshot())
        with (
            VideoBuffer.from_bytes(data) as game,
            patch(
                "builtins.input",
                side_effect=[
                    "/state 3 0 1 3",
                    "/state 1",
                    "/state",
                    "/state 3 4",
                    "/state 1 bad",
                    "/state -1",
                    "/quit",
                ],
            ),
            patch("builtins.print") as output,
            patch(
                "tape.play.qwen", side_effect=AssertionError("Unexpected model call")
            ),
        ):
            session(game, VideoReader(game, ACTIONS))
            replies = [
                c.args[0]
                for c in output.call_args_list
                if c.args and isinstance(c.args[0], str) and c.args[0].startswith("[")
            ]
            self.assertEqual(
                list(map(json.loads, replies)),
                [
                    [
                        {"turn": i, "state": rows[i][0], "events": rows[i][1]}
                        for i in (3, 0, 1, 3)
                    ],
                    rows[1],
                    rows[3],
                ],
            )
            self.assertEqual(
                sum(c.args == ("Unknown turn.",) for c in output.call_args_list), 3
            )
            self.assertEqual(list(game), rows)
