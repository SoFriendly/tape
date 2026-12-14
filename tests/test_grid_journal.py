import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from tape.grid_journal import GridJournal
from tape.grid_stream import GridFollower, GridStream
from tape.journal import Journal, JournalReader
from tape.play import START, play
from tape.sightings import event_context


class GridJournalTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "campaign.db"
        self.rows = [
            [{"hp": i}, [{"action": "look", "player": str(i), "succeeded": bool(i)}]]
            for i in range(3)
        ]
        self.frames = np.random.default_rng(2).integers(
            0, 256, size=(3, 64, 128), dtype=np.uint8
        )
        self.pos = np.zeros((3, 1, 2, 2), dtype=int)

    def open(self):
        return GridJournal(self.path, (64, 128), (1, 2), codec="aligned")

    def test_grid_page_size_and_single_frame_validation(self):
        args = self.path, (64, 128), (1, 2)
        view = self.frames[0, :, ::-1]
        original = view.copy()
        view.setflags(write=False)
        with GridJournal(*args, codec="zstd", page_size=2048) as j:
            for value in [-1, 256]:
                bad = view.astype(np.int16)
                bad[0, 0] = value
                with self.assertRaises(ValueError):
                    j.append(self.rows[:1], [bad], self.pos[:1])
            outside = np.full(self.pos[:1].shape, 2**31, dtype=np.uint32)
            with self.assertRaises(ValueError):
                j.append(self.rows[:1], [view], outside)
            self.assertEqual(len(j), 0)
            j.append(self.rows[:1], [view], self.pos[:1].astype(np.int16))
            j.append(self.rows[1:2], [self.frames[1]], self.pos[1:2].astype(np.int32))
        self.frames[0].fill(0)
        with self.assertRaisesRegex(ValueError, "page size"):
            GridJournal(*args, codec="zstd", page_size=4096)
        with GridJournal(*args, codec="zstd") as j:
            self.assertEqual(j.db.execute("PRAGMA page_size").fetchone()[0], 2048)
            self.assertEqual(len(j), 2)
            np.testing.assert_array_equal(j.grid.recall(0), original)
            np.testing.assert_array_equal(j.grid.recall(1), self.frames[1])

    def test_reopen_and_repeated_payload(self):
        with self.open() as j, GridFollower(self.path) as f:
            for n in range(2):
                self.assertEqual(j.append(self.rows, self.frames, self.pos), 3 * n)
                self.assertEqual(len(f), 3 * (n + 1))
                self.assertEqual(
                    f.reports_at(9, 2, n * 3 + 1),
                    {(0, 0): self.frames[1, 2, 9], (0, 1): self.frames[1, 2, 73]},
                )
            self.assertEqual(
                j.db.execute("SELECT video FROM payload WHERE start=3").fetchone(), (0,)
            )
            self.assertEqual(f.decoded_frames, 3)
            saved = f.recall(4)
            saved[:] = 0
            np.testing.assert_array_equal(f.recall(4), self.frames[1])
            with self.assertRaises(IndexError):
                f.recall(6)
            self.pos[:, :, 1] = 500
            j.append(self.rows, self.frames, self.pos)
            self.assertEqual(f.reports_at(9, 2, 8), {(0, 0): self.frames[2, 2, 9]})
        with self.open() as j:
            self.assertEqual([j.recall(t) for t in range(9)], self.rows * 3)
            reader = JournalReader(j, ["look"])
            self.assertEqual(reader.ordinal_match("look", 7, None), (6, 0))
            self.assertEqual(reader.ordinal_match("look", 3, True), (4, 0))
            self.assertEqual(reader.ordinal_match("look", 3, False), (6, 0))
            j.db.execute("UPDATE payload SET video=3 WHERE start=3")
            j.db.commit()
            with self.assertRaises(OSError):
                j.grid.reports_at(0, 0, 3)

    def test_interactive(self):
        def observe(turn, state, events):
            if events and events[0]["action"] == "drop key":
                raise RuntimeError("Camera failed")
            frame = np.zeros((64, 64), np.uint8)
            frame[0, 0] = state["inventory"].get("key", 0)
            state["player"]["hp"] = 0
            return frame, [[[turn, 0]]]

        with GridJournal(self.path, (64, 64), observe=observe) as game:
            game.record(START, [])
            play(game, "Get the key", "take key")
            with self.assertRaises(RuntimeError):
                play(game, "Discard it", "drop key")
            self.assertEqual(len(game), 2)
            self.assertEqual(game.grid.observed_at(1, 0, 1), (1, 1))
            self.assertEqual(game.recall(1)[0]["player"]["hp"], START["player"]["hp"])
            self.assertEqual(game.recall(1)[1][0]["player"], "Get the key")
            self.assertEqual(game.recall(1)[0]["inventory"]["key"], 1)

    def test_writer_guards(self):
        with self.open() as j, self.open() as stale:
            with self.assertRaises(ValueError):
                j.append(self.rows[:1], self.frames, self.pos)
            with self.assertRaises(ValueError):
                j.record({}, [])
            j.append(self.rows, self.frames, self.pos)
            with self.assertRaises(RuntimeError):
                stale.append(self.rows, self.frames, self.pos)
        for factory in (
            lambda: Journal(self.path),
            lambda: GridStream(self.path, (64, 128), (1, 2), codec="aligned"),
            lambda: GridJournal(self.path, (64, 128)),
        ):
            with self.assertRaises(ValueError):
                factory()
        with (
            self.open() as j,
            GridJournal(":memory:", (64, 128), (1, 2), codec="aligned") as other,
        ):
            other.append(self.rows, self.frames, self.pos)
            with self.assertRaises(ValueError):
                event_context(JournalReader(j, ["look"]), other.grid, "When?", 0, 0)

    def test_rollback_and_retry(self):
        with self.open() as j, GridFollower(self.path) as follower:
            j.db.execute(
                "CREATE TEMP TRIGGER abort AFTER INSERT ON payload BEGIN SELECT RAISE(ABORT,'failure'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                j.append(self.rows, self.frames, self.pos)
            self.assertEqual(len(j), 0)
            self.assertEqual(len(follower), 0)
            for name in (
                "blocks",
                "payload",
                "grid_blocks",
                "ranks",
                "actions",
                "outcomes",
                "paths",
            ):
                self.assertEqual(
                    j.db.execute(f"SELECT count(*) FROM {name}").fetchone()[0], 0
                )
            j.db.execute("DROP TRIGGER abort")
            self.assertEqual(j.append(self.rows, self.frames, self.pos), 0)
            self.assertEqual(len(follower), 3)

    def test_abrupt_exit(self):
        # Kill the producer after the second batch has updated every table,
        # before SQLite can commit. The first acknowledged batch must survive.
        script = """
import os,sys
import numpy as np
from tape.grid_journal import GridJournal
j=GridJournal(sys.argv[1],(64,64))
pos=np.zeros((1,1,1,2),int)
image=np.full((1,64,64),23,np.uint8)
j.append([({"hp":9},[{"action":"look"}])],image,pos)
j.db.create_function("crash",0,lambda:os._exit(81))
j.db.execute("CREATE TEMP TRIGGER crash AFTER UPDATE ON campaign BEGIN SELECT crash(); END")
j.append([({"hp":0},[{"action":"die"}])],image+1,pos)
"""
        result = subprocess.run(
            [sys.executable, "-c", script, str(self.path)], check=False, timeout=30
        )
        self.assertEqual(result.returncode, 81)
        with GridJournal(self.path, (64, 64)) as j:
            self.assertEqual(len(j), 1)
            self.assertEqual(j.recall(0), [{"hp": 9}, [{"action": "look"}]])
            self.assertEqual(j.grid.observed_at(1, 1, 0), (0, 23))
            self.assertEqual(
                j.db.execute("SELECT name FROM actions").fetchall(), [("look",)]
            )
            self.assertEqual(j.db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(
                j.append(
                    [({"hp": 8}, [])], self.frames[:1, :, :64], self.pos[:1, :, :1]
                ),
                1,
            )
            self.assertEqual(j.grid.observed_at(1, 1, 1), (1, self.frames[0, 1, 1]))
