import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from tape import LiveTape
from tape.live import VIEW, _rgb_box
from tape.stream import _rgb
from tape.vt_native import vt_decode_color, vt_decode_color_at, vt_encode_color


class ColorSeekTests(unittest.TestCase):
    def test_two_keyframes_and_batch_boundary(self):
        rng = np.random.default_rng(13)
        frames = rng.integers(1024, size=(42, 96, 64), dtype=np.uint16)
        data = b"".join(
            vt_encode_color(chunk, quality=74) for chunk in [frames[:35], frames[35:]]
        )
        args = {"width": 64, "height": 64, "expected_frames": len(frames)}
        all_frames = vt_decode_color(data, **args)
        for pos in rng.permutation(len(frames)):
            frame = vt_decode_color_at(data, position=int(pos), **args)
            np.testing.assert_array_equal(frame, all_frames[pos])
            self.assertEqual(frame.base.nbytes, frame.nbytes)
        for pos in (-1, 42, True, 2**32):
            with self.assertRaises(ValueError):
                vt_decode_color_at(data, position=pos, **args)
        with self.assertRaises(RuntimeError):
            vt_decode_color_at(data, position=0, width=64, height=64, expected_frames=1)

    def test_crops_match_full_conversion(self):
        rng = np.random.default_rng(25)
        frame = rng.integers(1024, size=(864, 960), dtype=np.uint16)
        full = _rgb(frame)
        boxes = [(0, 0, 1, 1), (959, 575, 960, 576), (1, 1, 959, 575), (2, 3, 21, 522)]
        for _ in range(100):
            x, r = sorted(rng.choice(961, 2, replace=False))
            y, b = sorted(rng.choice(577, 2, replace=False))
            boxes.append(tuple(map(int, (x, y, r, b))))
        for box in boxes:
            self.assertEqual(
                _rgb_box(frame, box).tobytes(), full.crop(box).tobytes(), box
            )

    def test_partial_patch(self):
        im = Image.fromarray(
            np.random.default_rng(9).integers(
                256, size=(*VIEW[::-1], 3), dtype=np.uint8
            )
        )
        with LiveTape(codec="hybrid", exact_box=(11, 13, 148, 224)) as tape:
            key = tape.put_clip([(0, {}, [], im)], agent="dm")[0]
            full = tape.picture(key)
            for box in [(17, 19, 203, 300), (0, 0, 22, 25), (149, 225, 255, 297)]:
                self.assertEqual(
                    tape.picture(key, box=box).tobytes(), full.crop(box).tobytes()
                )
            with patch("tape.live.vt_decode_color_at", side_effect=AssertionError):
                box = (13, 14, 141, 223)
                self.assertEqual(
                    tape.picture(key, box=box).tobytes(), im.crop(box).tobytes()
                )
