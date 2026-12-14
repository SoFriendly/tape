import os
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tape.bell_grid import BellGrid, observe
from tape.grid_journal import GridSnapshot
from tape.grid_stream import GridFollower
from tape.journal import JournalReader
from tape.play import ACTIONS, START, play


class InteractiveStorageTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "campaign"

    def game(self):
        return BellGrid(self.path, codec="observed-zstd")

    def test_crash_and_snapshot_across_seal(self):
        script = """
from tape.bell_grid import BellGrid
from tape.play import START,play
import sys,os
g=BellGrid(sys.argv[1],codec="observed-zstd")
g.record(START,[])
for t in range(1,127):
    play(g,f'look #{t}',"look")
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", script, os.fspath(self.path)], check=True)
        with self.game() as g, GridSnapshot(self.path) as old:
            self.assertEqual(len(old.tail), 127)
            reader = JournalReader(g, ACTIONS[:-1])
            reader.warm_history()
            self.assertEqual(reader.ordinal_match("look", 126, True), (126, 0))
            self.assertEqual(old.recall(126)[1][0]["player"], "look #126")
            play(g, "look #127", "look")
            self.assertFalse(g.tail)
            self.assertEqual(len(old.grid), 127)
            self.assertEqual(old.grid.observed_at(32, 32, 126), (126, 4))
            self.assertEqual(reader.ordinal_match("look", 127, True), (127, 0))
            self.assertEqual(g.recall(127)[1][0]["player"], "look #127")
            play(g, "look #128", "look")
            with GridSnapshot(self.path) as current:
                self.assertEqual(len(current.tail), 1)
                self.assertEqual(
                    JournalReader(current, ACTIONS[:-1]).ordinal_match(
                        "look", 128, None
                    ),
                    (128, 0),
                )
                self.assertEqual(current.recall(128), g.recall(128))
                self.assertEqual(
                    current.grid.frame_bytes(128), old.grid.frame_bytes(126)
                )
            self.assertEqual(len(old), 127)
        with self.game() as g:
            self.assertFalse(g.tail)
            self.assertEqual(len(g), 129)

    def test_abort_at_seal_and_switch_to_batch(self):
        with self.game() as g:
            g._record_interval = 2
            g.record(START, [])
            g.db.execute(
                "CREATE TEMP TRIGGER fail BEFORE INSERT ON grid_blocks BEGIN SELECT RAISE(ABORT,'failed'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                play(g, "go well", "go well")
            self.assertEqual(len(g.tail), 1)
            with GridSnapshot(self.path) as snap:
                self.assertEqual(len(snap.grid), 1)
                self.assertEqual(len(snap.tail), 1)
                self.assertEqual(
                    snap.db.execute("SELECT count(*) FROM blocks").fetchone()[0], 0
                )
            g.db.execute("DROP TRIGGER fail")
            frame, pos = observe(1, START, [])
            self.assertEqual(g.append([(START, [])], [frame], [pos]), 1)
            self.assertEqual(g.recall(1), [START, []])
            self.assertFalse(g.tail)
            self.assertEqual(len(g.grid), 2)

    def test_reused_frames_extend_and_budget(self):
        with self.game() as g, GridFollower(self.path) as f:
            g.record(START, [])
            for _ in range(4):
                play(g, "look", "look")
            self.assertLess(f.warm_frames(), 8192)
            self.assertIs(f.frame_bytes(0), f.frame_bytes(4))
            f.recall(0)[:] = 255
            self.assertEqual(int(f.recall(0)[0, 0]), 0)
            with self.assertRaises(IndexError):
                f.frame_bytes(-1)
            play(g, "go well", "go well")
            new = f.frame_bytes(5)
            self.assertNotEqual(new, f.frame_bytes(0))
            f.warm_frames()
            count = f.decoded_frames
            self.assertEqual(f.frame_bytes(5), new)
            self.assertEqual(f.decoded_frames, count)
            with self.assertRaises(MemoryError):
                f.warm_frames(max_bytes=8192)
            self.assertIsNone(f._images)
            self.assertEqual(f.frame_bytes(5), new)
            with self.assertRaises(ValueError):
                f.warm_frames(max_bytes=-1)
