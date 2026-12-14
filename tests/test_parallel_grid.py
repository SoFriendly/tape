import sqlite3
import unittest
from threading import Event, get_ident
from unittest.mock import patch

import numpy as np

from tape import grid_stream
from tape.grid_journal import GridJournal


class ParallelGridTests(unittest.TestCase):
    def setUp(self):
        self.frames = np.zeros((4, 64, 64), np.uint8)
        self.frames[:, 0, 0] = [6, 1, 9, 3]
        self.pos = np.zeros((4, 1, 1, 2), np.int32)
        self.rows = [({"turn": t}, []) for t in range(4)]

    def append(self, j):
        return j.append(self.rows, self.frames, self.pos)

    def test_overlap_and_duplicate(self):
        main = get_ident()
        started = Event()
        indexed = Event()
        finish = grid_stream._finish
        with GridJournal(
            ":memory:", (64, 64), codec="sparse-motion", parallel=True
        ) as j:
            original = j._index_rows

            def encode(*args):
                self.assertNotEqual(main, get_ident())
                started.set()
                self.assertTrue(indexed.wait(5))
                return finish(*args)

            def index(rows):
                self.assertEqual(main, get_ident())
                self.assertTrue(started.wait(5))
                paths = original(rows)
                indexed.set()
                return paths

            with (
                patch.object(grid_stream, "_finish", side_effect=encode) as spy,
                patch.object(j, "_index_rows", side_effect=index),
            ):
                self.assertEqual(self.append(j), 0)
                self.assertEqual(self.append(j), 4)
                self.assertEqual(spy.call_count, 1)
            for t in range(8):
                np.testing.assert_array_equal(j.grid.recall(t), self.frames[t % 4])
                self.assertEqual(tuple(j.recall(t)), self.rows[t % 4])

    def test_single_turn_keeps_inline_path_after_batch(self):
        owner = get_ident()
        original = grid_stream._finish

        def inline(*args):
            self.assertEqual(get_ident(), owner)
            return original(*args)

        with GridJournal(
            ":memory:", (64, 64), codec="sparse-steps", parallel=True
        ) as j:
            self.append(j)
            with patch.object(grid_stream, "_finish", side_effect=inline) as spy:
                self.assertEqual(
                    j.append(self.rows[:1], self.frames[:1], self.pos[:1]), 4
                )
                spy.assert_called_once()
            np.testing.assert_array_equal(j.grid.recall(4), self.frames[0])

    def test_encoder_error_rolls_back_and_allows_retry(self):
        with GridJournal(
            ":memory:", (64, 64), codec="sparse-steps", parallel=True
        ) as j:
            with (
                patch.object(grid_stream, "_finish", side_effect=ValueError("encode")),
                self.assertRaisesRegex(ValueError, "encode"),
            ):
                self.append(j)
            self.assertEqual(len(j), 0)
            self.assertEqual(len(j.grid), 0)
            self.assertEqual(
                j.db.execute("SELECT count(*) FROM blocks").fetchone(), (0,)
            )
            self.assertEqual(self.append(j), 0)

    def test_sql_error_drains_pending_job(self):
        started = Event()
        release = Event()
        done = Event()
        with GridJournal(
            ":memory:", (64, 64), codec="sparse-steps", parallel=True
        ) as j:

            def encode(*args):
                started.set()
                self.assertTrue(release.wait(5))
                done.set()
                raise ValueError("worker")

            def fail(*args):
                self.assertTrue(started.wait(5))
                release.set()
                raise sqlite3.IntegrityError("index")

            with (
                patch.object(grid_stream, "_finish", side_effect=encode),
                patch.object(j, "_index_rows", side_effect=fail),
                self.assertRaisesRegex(sqlite3.IntegrityError, "index"),
            ):
                self.append(j)
            self.assertTrue(done.is_set())
            self.assertEqual(len(j), 0)
            self.assertEqual(self.append(j), 0)
