from io import BytesIO
from unittest import TestCase

import numpy as np
from PIL import Image

from tape.stream import Window, mosaic, packet


class StreamTests(TestCase):
    def test_colors_and_expiry(self):
        tiles = [
            Image.new("RGB", (64, 64), c) for c in ["red", "blue", "yellow", "green"]
        ]
        image = mosaic(tiles)
        source = BytesIO(packet([image, image], 0) + packet([image], 2))
        window = Window(2)
        window.receive(source)
        window.receive(source)
        self.assertRaises(IndexError, window.recall, 0)
        frame = window.recall(2)
        for point in [(32, 32), (96, 32), (32, 96), (96, 96)]:
            np.testing.assert_allclose(
                image.getpixel(point), frame.getpixel(point), atol=8
            )

    def test_invalid_segments(self):
        data = packet([Image.new("RGB", (128, 128))], 0)
        window = Window()
        self.assertRaises(EOFError, window.receive, BytesIO(data[:-1]))
        self.assertRaises(
            ValueError, window.receive, BytesIO(data[:-1] + bytes([data[-1] ^ 1]))
        )
        window.receive(BytesIO(data))
        self.assertRaises(ValueError, window.receive, BytesIO(data))
