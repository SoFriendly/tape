from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import numpy as np

from tape import Tape
from tape.grid import _HEADER
from tape.sightings import ask_map


class ViewTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "views"
        self.tape = Tape(255)
        self.origins = np.full((7, 2, 3, 2), 500, dtype=np.int32)
        self.origins[1, 0, 0] = (-5, -5)
        self.origins[2, 0, 1] = (0, 0)
        self.origins[2, 1, 2] = (-13, -7)
        self.origins[6, 0, 2] = (0, 0)
        rng = np.random.default_rng(124)
        for t in range(7):
            image = rng.integers(0, 256, (128, 192), dtype=np.uint8)
            if t == 2:
                image[0, 64] = 0
                image[71, 141] = 255
            self.tape.record(image)

    def test_replay(self):
        for codec in ("aligned", "motion", "zstd", "xor"):
            self.tape.save_indexed(
                self.path, codec=codec, quality=100, interval=3, origins=self.origins
            )
            with Tape.open(self.path) as r:
                self.assertEqual(r.layout, (2, 3))
                self.assertEqual(r.reports_at(0, 0, 5), {})
                self.assertIsNone(r.last_reports(0, 0, at_or_before=0))
                self.assertEqual(r.decoded_frames, 0)
                self.assertEqual(
                    r.last_reports(0, 0, at_or_before=5), (2, {(0, 1): 0, (1, 2): 255})
                )
                self.assertEqual(r.reports_at(0, 0, 2), {(0, 1): 0, (1, 2): 255})
                self.assertEqual(r.decoded_frames, 3)
                self.assertEqual(r.view(0, 0).last_seen(0, 0)[0], 1)
                self.assertEqual(r.view(0, 1).observed_at(0, 0, 2), (2, 0))
                self.assertIsNone(r.view(0, 1).observed_at(64, 0, 2))
                self.assertEqual(r.last_reports(0, 0)[0], 6)
                answer, _ = ask_map(
                    r,
                    "What was last seen at (0,0) by turn 5?",
                    model=lambda q: ("last", 10),
                )
                self.assertEqual(
                    answer["observation"],
                    {
                        "turn": 2,
                        "reports": [
                            {"row": 0, "column": 1, "label": 0},
                            {"row": 1, "column": 2, "label": 255},
                        ],
                    },
                )
                with self.assertRaises(ValueError):
                    r.observed_at(0, 0, 2)
                with self.assertRaises(IndexError):
                    r.view(1, -1)
                with self.assertRaises(IndexError):
                    r.reports_at(0, 0, 7)
                view = r.view(1, 2)
                for t in range(7):
                    original = self.tape.recall(t)
                    np.testing.assert_array_equal(r.recall(t), original)
                    np.testing.assert_array_equal(view.recall(t), original[64:, 128:])
            with self.assertRaises(ValueError):
                view.last_seen(0, 0)

    def test_invalid_shapes_and_tampering(self):
        for shape in [(7, 0, 1, 2), (7, 3, 1, 2), (6, 2, 3, 2), (7, 2, 3, 1)]:
            with self.assertRaises(ValueError):
                self.tape.save_indexed(
                    self.path, codec="xor", origins=np.zeros(shape, dtype=int)
                )
        self.tape.save_indexed(self.path, codec="xor", origins=self.origins)
        data = self.path.read_bytes()
        for offset in (_HEADER.size + 32, _HEADER.size + 40):
            bad = bytearray(data)
            bad[offset] ^= 1
            self.path.write_bytes(bad)
            with self.assertRaises(ValueError):
                Tape.open(self.path)
