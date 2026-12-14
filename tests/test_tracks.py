import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from tape import Tape, tracks
from tape.grid_journal import GridJournal, GridSnapshot


class TrackTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "guards"
        self.frames = [
            tracks.frame([[255, 0, 4], [0, 0, 4]]),
            tracks.frame([[0, 0, 4], [255, 0, 4]]),
            tracks.frame([[0, 0, 0], [255, 0, 4]]),
            tracks.frame([[17, 20, 9], [17, 20, 4]]),
        ]

    def test_swap_absence_reappearance_and_same_cell(self):
        tape = Tape(255)
        for image in self.frames:
            tape.record(image)
        for codec in (
            "mask-motion",
            "mask-steps",
            "sparse-motion",
            "sparse-steps",
            "motion",
            "motion-steps",
            "steps",
            "xor",
            "zstd",
        ):
            tape.save_indexed(self.path, codec=codec, interval=3, quality=100)
            with Tape.open(self.path) as reader:
                self.assertEqual(tracks.entity_at(reader, 0, 3), (17, 20, 9))
                self.assertEqual(reader.decoded_frames, 1)
                self.assertEqual(tracks.entity_at(reader, 1, 3), (17, 20, 4))
                self.assertIsNone(tracks.entity_at(reader, 0, 2))
                self.assertEqual(tracks.entity_at(reader, 0, 0), (255, 0, 4))
                self.assertEqual(tracks.entity_at(reader, 0, 1), (0, 0, 4))
                self.assertEqual(tracks.entity_at(reader, 1, 1), (255, 0, 4))
                self.assertIsNone(tracks.entity_at(reader, 4095, 1))
                self.assertEqual(reader.decoded_frames, 4)
                with self.assertRaises(IndexError):
                    tracks.entity_at(reader, -1, 1)

    def test_live_commits(self):
        rows = [({"hp": i}, [{"guard": 0, "turn": i}]) for i in range(4)]
        for codec in (
            "mask-motion",
            "mask-steps",
            "sparse-motion",
            "sparse-steps",
            "motion",
            "motion-steps",
            "steps",
        ):
            path = self.path.with_name(codec)
            with GridJournal(path, tracks.SHAPE, codec=codec) as journal:
                journal.append(
                    rows[:3], self.frames[:3], np.zeros((3, 1, 1, 2), np.int32)
                )
                with GridSnapshot(path) as snap:
                    journal.append(
                        rows[3:], self.frames[3:], np.zeros((1, 1, 1, 2), np.int32)
                    )
                    self.assertIsNone(tracks.entity_at(snap.grid, 0, 2))
                    with self.assertRaises(IndexError):
                        tracks.entity_at(snap.grid, 0, 3)
            with GridSnapshot(path) as snap:
                for t in reversed(range(4)):
                    self.assertEqual(tuple(snap.recall(t)), rows[t])
                    np.testing.assert_array_equal(snap.grid.recall(t), self.frames[t])

    def test_repair_before_accumulating_deltas(self):
        tape = Tape(255)
        frames = np.random.default_rng(472).integers(0, 256, (9, 64, 64), np.uint8)
        for frame in frames:
            tape.record(frame)
        tape.save_indexed(self.path, codec="motion-steps", interval=4, quality=5)
        with Tape.open(self.path) as reader:
            self.assertGreater(sum(entry[2] for entry in reader.entries), 0)
            for t in (8, 3, 7, 4, 0, 1, 2, 5, 6):
                np.testing.assert_array_equal(reader.recall(t), frames[t])

    def test_reject_invalid_rows(self):
        for bad in (
            [[0, 1, 0]],
            [[-1, 0, 1]],
            [[256, 0, 1]],
            [[1.0, 2.0, 3.0]],
            [[1, 2]],
            np.zeros((4097, 3), np.uint8),
        ):
            with self.assertRaises(ValueError):
                tracks.frame(bad)
