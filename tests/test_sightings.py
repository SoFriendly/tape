from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from tape import Tape
from tape.sightings import ask_map, sighting


class SightingTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "views"
        tape = Tape(255)
        for label in (0, 222, 77, 5):
            tape.record(np.full((64, 64), label, dtype=np.uint8))
        tape.save_indexed(
            path,
            codec="aligned",
            interval=1,
            origins=[(-5, 0), (90, 90), (-5, 0), (90, 90)],
        )
        self.reader = Tape.open(path)
        self.addCleanup(self.reader.close)

    def test_stale_and_absent(self):
        for turn in (1, 3):
            self.assertIsNone(sighting(self.reader, -1, 1, turn, "exact"))
        self.assertEqual(self.reader.decoded_frames, 0)
        self.assertEqual(
            sighting(self.reader, -1, 1, 1, "last"), {"turn": 0, "label": 0}
        )
        self.assertEqual(
            sighting(self.reader, -1, 1, 3, "last"), {"turn": 2, "label": 77}
        )
        self.assertEqual(self.reader.decoded_frames, 2)

    def test_query(self):
        model = Mock(return_value=("last", 50))
        result, cost = ask_map(
            self.reader, "Last seen at (-1, 1) by tick 1?", model=model
        )
        self.assertEqual(
            result, {"mode": "last", "observation": {"turn": 0, "label": 0}}
        )
        self.assertEqual(cost, 50)
        self.assertNotIn("77", model.call_args.args[0])
        model.return_value = ("exact", 5)
        result, _ = ask_map(self.reader, "Now at (-1,1)?", model=model)
        self.assertIsNone(result["observation"])

    def test_ambiguous(self):
        model = Mock(return_value=("unrecognized", 1))
        for q in (
            "turn 1",
            "(-1,1) or (90,90)",
            "(-1,1) turn -1",
            "(-1,1) tick 1 or turn 2",
        ):
            with self.assertRaises(ValueError):
                ask_map(self.reader, q, model=model)
        with self.assertRaises(IndexError):
            ask_map(self.reader, "(-1,1) tick 4", model=model)
        model.assert_not_called()
        result, _ = ask_map(self.reader, "Describe (-1,1)", model=model)
        self.assertEqual(result, {"mode": "unknown", "observation": None})
        self.assertEqual(self.reader.decoded_frames, 0)
