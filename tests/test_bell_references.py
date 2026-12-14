import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from tape.bell_grid import BellGrid, observe
from tape.grid_journal import GridSnapshot
from tape.grid_stream import GridFollower
from tape.play import START, play


class BellReferenceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "campaign"

    def open(self):
        return BellGrid(self.path, codec="observed-zstd")

    def test_single_hop_and_reopen(self):
        with self.open() as g, GridFollower(self.path) as follower:
            g.record(START, [])
            play(g, "go well", "go well")
            play(g, "go inn", "go inn")
            self.assertEqual(follower.observed_at(32, 32, 2), (2, 4))
            self.assertIsNone(follower.observed_at(96, 32, 2))
            self.assertEqual(follower.last_seen(96, 32), (1, 4))
            self.assertEqual(
                g.db.execute(
                    "SELECT coords,digest,length(checksum) FROM grid_blocks WHERE start=2"
                ).fetchone(),
                (None, None, 32),
            )
        with self.open() as g:
            play(g, "look", "look")
            self.assertEqual(
                g.db.execute("SELECT video FROM payload WHERE start=3").fetchone(), (0,)
            )
        with GridSnapshot(self.path) as snap:
            snap.grid.warm_points()
            snap.grid.warm_frames()
            self.assertEqual(snap.grid.observed_at(32, 32, 3), (3, 4))
            self.assertEqual(
                snap.grid.frame_bytes(3), observe(0, START, [])[0].tobytes()
            )

    def test_same_image_different_origins_and_batches(self):
        frames = np.zeros((2, 64, 64), np.uint8)
        rows = [(START, [])] * 2
        with self.open() as g:
            for x in (0, 64, 0):
                g.append(rows, frames, [[[(x, 0)]], [[(x, 1)]]])
            self.assertEqual(
                g.db.execute(
                    "SELECT start FROM grid_blocks WHERE digest IS NOT NULL ORDER BY start"
                ).fetchall(),
                [(0,), (2,)],
            )
            self.assertEqual(g.grid.observed_at(0, 64, 5), (5, 0))
            self.assertIsNone(g.grid.observed_at(0, 64, 4))
            self.assertIsNone(g.grid.observed_at(0, 64, 3))

    def test_corrupt_reference(self):
        with self.open() as g:
            g.record(START, [])
            play(g, "go well", "go well")
            play(g, "go inn", "go inn")
            play(g, "look", "look")
        with sqlite3.connect(self.path) as db:
            for bad in [1, 2, 3, 40, -1]:
                with self.subTest(bad=bad):
                    db.execute("UPDATE payload SET video=? WHERE start=3", (bad,))
                    db.commit()
                    with (
                        GridFollower(self.path) as follower,
                        self.assertRaises(OSError),
                    ):
                        follower.recall(3)
            db.execute("UPDATE payload SET video=0 WHERE start=3")
            db.execute("UPDATE grid_blocks SET checksum=zeroblob(32) WHERE start=3")
        db.close()
        with GridFollower(self.path) as follower, self.assertRaises(OSError):
            follower.warm_frames()

    def test_old_format_stays_writable(self):
        with self.open() as g:
            g.db.execute("UPDATE bell_camera SET version=1")
            g.db.commit()
        with self.open() as g:
            g.record(START, [])
            play(g, "look", "look")
            self.assertEqual(
                g.db.execute(
                    "SELECT length(digest) FROM grid_blocks WHERE start=1"
                ).fetchone(),
                (32,),
            )
            self.assertEqual(g.grid.frame_bytes(0), g.grid.frame_bytes(1))
