from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from PIL import Image
from tape.stream import ReplayWindow, VisualMemory, packet, mosaic


class ReplayTests(TestCase):
    def test_eviction(self):
        images = [Image.new("RGB", (64, 64), color) for color in ["red", "blue"]]
        first = packet(images, 100)
        second = packet(images, 102)
        for window in [
            ReplayWindow(max_segments=1),
            ReplayWindow(byte_budget=max(len(first), len(second))),
        ]:
            for data in [first, second]:
                window.receive(BytesIO(data))
            self.assertEqual(window.decoded_frames, 0)
            self.assertRaises(IndexError, window.recall, 101)
            self.assertEqual(window.recall(103).size, (64, 64))
            self.assertEqual(window.decoded_frames, 2)
            self.assertLessEqual(window.retained_bytes, window.byte_budget)
        self.assertRaises(
            ValueError, ReplayWindow(byte_budget=1).receive, BytesIO(first)
        )

    @patch("tape.stream.inspect_frame")
    @patch("tape.stream.qwen")
    def test_targeted_recall(self, planner, vision):
        im = mosaic(
            [
                Image.new("RGB", (64, 64), color)
                for color in ("red", "green", "blue", "yellow")
            ]
        )
        window = ReplayWindow(max_segments=1)
        memory = VisualMemory(window, ["A", "B", "C", "D"])
        memory.mark(0, "handoff")
        memory.mark(3, "handoff")
        window.receive(BytesIO(packet([im, im], 0)))
        window.receive(BytesIO(packet([im, im], 2)))
        planner.return_value = (
            '{"panel":"C","event":"handoff","which":"second","offset":-1}',
            99,
        )
        vision.return_value = ("blue", 79)
        result = memory.ask(
            "Which color was in C immediately before the second handoff?"
        )
        self.assertEqual((result["frame"], result["reply"]), (2, "blue"))
        crop = vision.call_args.args[0]
        self.assertEqual(crop.size, (64, 64))
        self.assertGreater(crop.getpixel((10, 10))[2], 230)
        self.assertNotIn("blue", planner.call_args.args[0])
        for which, status in [("unique", "ambiguous"), ("first", "expired")]:
            planner.return_value = (
                '{"panel":"C","event":"handoff","which":"' + which + '","offset":0}',
                99,
            )
            self.assertEqual(
                memory.ask(
                    "Which color was in C at first handoff?"
                    if which == "first"
                    else "Which color was in C at handoff?"
                )["status"],
                status,
            )
        vision.assert_called_once()
        self.assertEqual(window.decoded_frames, 2)
