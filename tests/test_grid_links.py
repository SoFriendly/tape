import os
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from tape.grid_journal import GridJournal, GridSnapshot
from tape.grid_stream import GridFollower, _links_digest
from tape.guards import GuardGrid
from tape.play import START, play


class GridLinkTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "guard.db"

    def game(self):
        return GuardGrid(self.path, codec="zstd")

    def test_visibility_and_origin_across_list_boundaries(self):
        with self.game() as g, GridFollower(self.path) as live:
            g.record(START, [])
            play(g, "go well", "go well")
            play(g, "go inn", "go inn")
            with GridSnapshot(self.path) as pinned:
                for t in range(3, 132):
                    action = "go well" if t % 2 else "go inn"
                    play(g, action, action)
                    self.assertEqual(len(live), t + 1)
                    self.assertEqual(live.observed_at(32 + 64 * (t % 2), 32, t), (t, 4))
                    self.assertIsNone(live.observed_at(32 + 64 * ((t + 1) % 2), 32, t))
                self.assertEqual(len(pinned.grid), 3)
                self.assertEqual(pinned.grid.last_seen(96, 32), (1, 4))
                self.assertEqual(pinned.grid.observed_at(32, 32, 2), (2, 4))
                with self.assertRaises(IndexError):
                    pinned.grid.recall(3)
            self.assertEqual(
                g.db.execute(
                    "SELECT start,n,length(coords) FROM grid_blocks WHERE digest IS NULL ORDER BY start"
                ).fetchall(),
                [(2, 64, 64), (66, 64, 64), (130, 2, 2)],
            )
            self.assertEqual(live.last_seen(32, 32), (130, 4))
        with GridSnapshot(self.path) as snap:
            snap.grid.warm_frames()
            self.assertEqual(snap.grid.decoded_frames, 2)
            for t in reversed(range(132)):
                self.assertEqual(snap.grid.frame_bytes(t), snap.grid.frame_bytes(t % 2))

    def test_warm_in_progress_group_and_budget(self):
        with self.game() as g, GridFollower(self.path) as live:
            g.record(START, [])
            play(g, "go well", "go well")
            play(g, "go inn", "go inn")
            budget = live.warm_frames()
            self.assertEqual(live.decoded_frames, 2)
            for t in range(3, 40):
                action = "go well" if t % 2 else "go inn"
                play(g, action, action)
            with self.assertRaises(MemoryError):
                live.warm_frames(max_bytes=budget)
            self.assertIsNone(live._images)
            live.warm_frames()
            decoded = live.decoded_frames
            for t in range(40, 80):
                action = "go well" if t % 2 else "go inn"
                play(g, action, action)
            live.warm_frames()
            self.assertEqual(live.decoded_frames, decoded)
            for t in range(80):
                self.assertIs(live.frame_bytes(t), live.frame_bytes(t % 2))

    def test_warm_rejects_bad_source_after_first_link(self):
        with self.game() as g, GridFollower(self.path) as live:
            g.record(START, [])
            play(g, "go well", "go well")
            play(g, "go inn", "go inn")
            live.warm_frames()
            play(g, "go well", "go well")
            play(g, "go inn", "go inn")
            g.db.execute("UPDATE grid_blocks SET checksum=zeroblob(32) WHERE start=0")
            g.db.commit()
            with self.assertRaises(OSError):
                live.warm_frames()
            self.assertIsNone(live._images)

    def test_width_change_and_restart_after_abrupt_exit(self):
        subprocess.run(
            [
                sys.executable,
                "-c",
                """
from tape.guards import GuardGrid
from tape.play import START,play
import os,sys
g=GuardGrid(sys.argv[1],codec="zstd")
g.record(START,[])
for i in range(255):
    play(g,"look","look")
play(g,"go well","go well")
play(g,"go inn","go inn")
os._exit(0)
""",
                os.fspath(self.path),
            ],
            check=True,
        )
        with self.game() as g:
            self.assertEqual(len(g), 258)
            play(g, "go well", "go well")
            play(g, "go inn", "go inn")
            self.assertEqual(
                g.db.execute(
                    "SELECT start,n,coords FROM grid_blocks WHERE start>=257 ORDER BY start"
                ).fetchall(),
                [(257, 1, b"\0"), (258, 2, b"\0\1\0\0")],
            )
            self.assertEqual(g.grid.last_seen(96, 32), (258, 4))
            self.assertEqual(g.grid.last_seen(32, 32), (259, 4))

    def test_abort_extension_and_retry(self):
        with self.game() as g:
            g.record(START, [])
            play(g, "look", "look")
            g.db.execute(
                "CREATE TEMP TRIGGER fail AFTER UPDATE ON grid_blocks BEGIN SELECT RAISE(ABORT,'failed'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                play(g, "look", "look")
            with GridSnapshot(self.path) as snap:
                self.assertEqual(len(snap), 2)
                self.assertEqual(len(snap.grid), 2)
            g.db.execute("DROP TRIGGER fail")
            play(g, "retry", "look")
            self.assertEqual(g.recall(2)[1][0]["player"], "retry")
            self.assertEqual(g.grid.last_seen(32, 32), (2, 4))

    def test_bad_checksums_width_and_indirect_targets(self):
        with self.game() as g:
            g.record(START, [])
            play(g, "look", "look")
            play(g, "go well", "go well")
            play(g, "go inn", "go inn")
            for data, checksum in [(b"\x00", bytes(32))] + [
                (b, _links_digest(3, 1, b))
                for b in (b"", bytes(9), b"\1", b"\3", b"\4")
            ]:
                with self.subTest(data=data), self.assertRaises(OSError):
                    g.db.execute(
                        "UPDATE grid_blocks SET coords=?,checksum=? WHERE start=3",
                        (data, checksum),
                    )
                    g.grid.recall(3)
                g.db.rollback()
            g.db.execute("UPDATE grid_blocks SET checksum=zeroblob(32) WHERE start=0")
            with self.assertRaises(OSError):
                g.grid.recall(3)
            g.db.rollback()
            g.db.execute("UPDATE grid_blocks SET checksum=zeroblob(32) WHERE start=3")
            g.db.commit()
            with self.assertRaises(OSError):
                play(g, "look", "look")

    def test_multi_camera_origins_mixed_batches_and_warm_points(self):
        frames = np.zeros((2, 64, 128), np.uint8)
        frames[0, :, 64:] = 8
        frames[1, :, :] = 9
        origins = np.array([[[(-1, 2), (63, 2)]], [[(4, 3), (68, 3)]]], np.int32)
        with GridJournal(
            self.path, (64, 128), (1, 2), codec="observed-zstd", group_refs=True
        ) as g:
            for x in (-1, 4, -1, 4):
                pos = origins[:1].copy()
                pos[0, 0, 0, 0] = x
                g.append([({}, [])], frames[:1], pos)
            for _ in range(2):
                g.append([({}, [])] * 2, frames, origins)
            self.assertEqual(
                g.db.execute(
                    "SELECT start,n FROM grid_blocks WHERE digest IS NULL"
                ).fetchall(),
                [(2, 2)],
            )
        with GridJournal(self.path, (64, 128), (1, 2), codec="observed-zstd") as g:
            g.append([({}, [])], frames[:1], origins[:1])
        with GridSnapshot(self.path) as snap:
            grid = snap.grid
            for warm in (False, True):
                if warm:
                    grid.warm_frames()
                    grid.warm_points()
                self.assertEqual(grid.reports_at(-1, 2, 2), {(0, 0): 0})
                self.assertEqual(grid.reports_at(-1, 2, 3), {})
                self.assertEqual(grid.reports_at(63, 2, 3), {(0, 0): 0, (0, 1): 8})
                self.assertEqual(
                    grid.last_reports(-1, 2, at_or_before=3), (2, {(0, 0): 0})
                )
                for t in range(9):
                    np.testing.assert_array_equal(
                        grid.recall(t), frames[int(t in (5, 7))]
                    )

    def test_legacy_campaign_stays_in_its_original_format(self):
        with self.game() as g:
            g.db.execute("UPDATE bell_guards SET version=1")
            g.db.commit()
        with self.game() as g:
            g.record(START, [])
            play(g, "look", "look")
            self.assertEqual(
                g.db.execute("SELECT video FROM payload WHERE start=1").fetchone(), (0,)
            )
            self.assertEqual(g.grid.last_seen(32, 32), (1, 4))
