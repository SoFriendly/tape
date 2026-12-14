import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from tape import tracks
from tape.grid_journal import GridJournal, GridSnapshot
from tape.guards import GuardGrid, patrol
from tape.play import START, play


class TrajectoryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "track.db"

    def append(self, game, frames):
        game.append(
            [({}, [])] * len(frames), frames, np.zeros((len(frames), 1, 1, 2), np.int32)
        )

    def test_mixed_blocks_and_bounds(self):
        for codec in ("sparse-motion", "sparse-steps", "mask-motion", "mask-steps"):
            path = self.path.with_name(codec)
            frames = [tracks.frame([[x, 1, 4], [0, 0, 0]]) for x in range(60)]
            dense = np.full(tracks.SHAPE, 7, np.uint8)
            groups = [frames[:3], [dense], frames[:3], [tracks.frame([[0, 0, 0]])]]
            groups += [frames[i : i + 3] for i in range(3, 60, 3)]
            with GridJournal(path, tracks.SHAPE, codec=codec) as game:
                for group in groups:
                    self.append(game, group)
            expected = np.stack(
                [f.reshape(3, -1)[:, [1, 0]].T for group in groups for f in group]
            )
            with GridSnapshot(path) as snap:
                grid = snap.grid
                for start, stop in [
                    (1, len(expected) - 1),
                    (0, 4),
                    (4, 9),
                    (9, 9),
                    (0, len(expected)),
                ]:
                    got = tracks.trajectory(grid, [1, 0], start, stop)
                    np.testing.assert_array_equal(got, expected[start:stop])
                    got.fill(123)
                for start, stop in [(-1, 2), (1, len(expected) + 1), (3, 2)]:
                    with self.assertRaises(IndexError):
                        tracks.trajectory(grid, [0], start, stop)
                for ids in [[], [-1], [4096]]:
                    with self.assertRaises(ValueError):
                        tracks.trajectory(grid, ids)

    def test_damage_outside_requested_id_fails_verification(self):
        with GridJournal(self.path, tracks.SHAPE, codec="sparse-motion") as game:
            self.append(game, [tracks.frame([[1, 1, 2], [2, 2, 2]])])
            self.append(game, [tracks.frame([[1, 1, 2], [3, 2, 2]])])
            with game.db:
                game.db.execute(
                    "UPDATE payload SET (video,side)=(SELECT video,side FROM payload WHERE start=0) WHERE start=1"
                )
        with (
            GridSnapshot(self.path) as snap,
            self.assertRaisesRegex(OSError, "Invalid grid block"),
        ):
            tracks.trajectory(snap.grid, [0])

    def test_mask_digest_distinguishes_location_time_and_shape(self):
        from tape.grid import _frame_digest

        a = np.zeros((2, 64, 64), np.uint8)
        for active in [0, 1, 1023, 1024, 4096]:
            a.fill(0)
            a[0].flat[:active] = 4
            before = _frame_digest(a, "mask-motion")
            self.assertEqual(before, _frame_digest(a, "mask-steps"))
            self.assertNotEqual(
                before, _frame_digest(a.reshape(1, 128, 64), "mask-motion")
            )
            b = a.copy()
            b[1, -1, -1] = 1
            self.assertNotEqual(before, _frame_digest(b, "mask-motion"))
            if active:
                self.assertNotEqual(
                    before, _frame_digest(a[::-1].copy(), "mask-motion")
                )
            if 0 < active < 4096:
                self.assertNotEqual(
                    before, _frame_digest(np.roll(a, 1, axis=1), "mask-motion")
                )

    def test_mask_digest_references_and_corruption(self):
        for mode in ("mask-steps", "mask-motion"):
            path = self.path.with_name(mode)
            with GridJournal(path, tracks.SHAPE, codec=mode, group_refs=True) as game:
                for x in [1, 2, 1, 1]:
                    self.append(game, [tracks.frame([[0, 0, 0], [x, 1, 4]])])
                game.grid.warm_frames()
                self.assertEqual(game.grid.frame_bytes(0), game.grid.frame_bytes(3))
                with game.db:
                    game.db.execute(
                        "UPDATE payload SET (video,side)=(SELECT video,side FROM payload WHERE start=0) WHERE start=1"
                    )
            with (
                GridSnapshot(path) as snap,
                self.assertRaisesRegex(OSError, "Invalid grid block"),
            ):
                tracks.trajectory(snap.grid, [0])

    def test_history_across_guard_changes(self):
        with (
            GuardGrid(self.path) as game,
            patch("tape.guards.randbelow", return_value=0),
        ):
            game.record(START, [])
            for i, action in enumerate(
                [
                    "take key",
                    "go well",
                    "take coin",
                    "take coin",
                    "unlock",
                    "go vault",
                    "take bell",
                    "ring",
                    "look",
                ]
            ):
                play(game, f"{action} #{i}", action)
            moves = list(patrol(game, "Mira", 0, 9))
            self.assertEqual(
                [(m["turn"], m["before"], m["room"]) for m in moves],
                [(3, "inn", "well"), (5, "well", "vault"), (8, "vault", None)],
            )
            self.assertEqual(moves[0]["events"][0]["player"], "take coin #2")
        with GridSnapshot(self.path) as snap:
            snap.grid.warm_frames()
            with patch.object(snap.grid, "_blocks", side_effect=AssertionError):
                self.assertEqual(list(patrol(snap, "Mira", 3, 9)), moves[1:])
                self.assertEqual(list(patrol(snap, "Mira", 0, 1)), [])
