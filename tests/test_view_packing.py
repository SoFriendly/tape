import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import sleep
from unittest.mock import patch

import numpy as np
from PIL import Image

from tape import vt_native
from tape.live import VIEW, _mask_region, _pack_views, _region_prefix
from tape.stream import _pack_frame
from tape.vt_native import pack_ycbcr


class ViewPacking(unittest.TestCase):
    def test_concurrent_first_use(self):
        start = Barrier(4, timeout=5)
        build = vt_native.build_native_videotoolbox

        def slow_build():
            sleep(0.05)
            return build()

        def prepare():
            frame = np.empty((3, 2), np.uint16)
            start.wait()
            pack_ycbcr(bytes([1]) * 12, frame)
            return frame

        with (
            patch.object(vt_native, "_LIB_CACHE", None),
            patch.object(vt_native, "_LIB_CHECKED", False),
            patch.object(
                vt_native, "build_native_videotoolbox", side_effect=slow_build
            ) as loader,
            ThreadPoolExecutor(max_workers=4) as pool,
        ):
            jobs = [pool.submit(prepare) for _ in range(4)]
            for job in jobs:
                np.testing.assert_array_equal(job.result(), np.full((3, 2), 4))
            loader.assert_called_once()

    def test_chroma_rounding_and_vector_tail(self):
        rng = np.random.default_rng(88)
        for w, h in [(2, 2), (14, 8), (16, 6), (18, 12), (34, 16), VIEW]:
            image = Image.fromarray(rng.integers(256, size=(h, w, 3), dtype=np.uint8))
            ref = np.empty((h * 3 // 2, w), np.uint16)
            _pack_frame(image, ref)
            packed = np.empty_like(ref)
            pack_ycbcr(image.convert("YCbCr").tobytes(), packed)
            np.testing.assert_array_equal(packed, ref)

    def test_ordered_frames_and_protected_pixels(self):
        rng = np.random.default_rng(55)
        for count, box in [
            (1, None),
            (3, (3, 1, 21, 20)),
            (4, None),
            (16, (544, 144, 896, 352)),
        ]:
            images = [
                Image.fromarray(
                    rng.integers(256, size=(VIEW[1], VIEW[0], 3), dtype=np.uint8)
                )
                for _ in range(count)
            ]
            actual, prefix = _pack_views((im.copy() for im in images), count, box)
            regions = bytearray()
            for im, frame in zip(images, actual, strict=True):
                if box:
                    _mask_region(im, box, regions)
                ref = np.empty_like(frame)
                _pack_frame(im, ref)
                np.testing.assert_array_equal(frame, ref)
            self.assertEqual(prefix, _region_prefix(regions, box))

    def test_invalid_native_buffers(self):
        valid = np.empty((3, 2), np.uint16)
        frozen = valid.copy()
        frozen.flags.writeable = False
        for target in [
            valid[:, ::-1],
            frozen,
            valid.astype(np.int16),
            np.empty((4, 2), np.uint16),
            np.empty((6, 1), np.uint16),
        ]:
            with self.assertRaises(ValueError):
                pack_ycbcr(bytes(12), target)
        with self.assertRaises(ValueError):
            pack_ycbcr(bytes(11), valid)
