import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from tape import grid_prefixes
from tape.grid_journal import GridJournal, GridSnapshot
from tape.grid_stream import GridFollower, GridStream


class PrefixTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "stream"
        self.frames = np.zeros((4, 64, 128), np.uint8)
        self.frames[:, 0, 0] = [2, 5, 1, 3]
        self.coords = np.zeros((4, 1, 2, 2), np.int32)
        self.coords[:, 0, 0] = (-64, 2)

    def stream(self, codec="sparse-motion"):
        return GridStream(self.path, (64, 128), (1, 2), codec=codec)

    def test_static_and_moving_origins_live(self):
        with self.stream() as w, GridFollower(self.path) as r:
            w.append(self.frames, self.coords)
            self.assertEqual(r.reports_at(-64, 2, 3), {(0, 0): 3})
            self.coords[3, 0, 0] = (-65, 2)
            w.append(self.frames, self.coords)
            self.assertEqual(r.reports_at(-65, 2, 7), {(0, 0): 3})
            self.assertEqual(
                w.db.execute(
                    "SELECT length(coords) FROM blocks ORDER BY start"
                ).fetchall(),
                [(16,), (64,)],
            )
            # The first hardware header can include extra session metadata.
            # Both blocks still use the very same mask.
            a, b = [
                v for (v,) in w.db.execute("SELECT video FROM payload ORDER BY start")
            ]
            self.assertEqual(a[0], 255)
            self.assertGreater(a[1], 0)
            self.assertGreater(a[2], 0)
            self.assertEqual(a[2], b[2])
            self.assertGreater(b[1], 0)
        with GridFollower(self.path) as r:
            np.testing.assert_array_equal(r.recall(7), self.frames[-1])
            self.assertEqual(r.decoded_frames, 4)

    def test_original_encoded_bytes_survive_reopen(self):
        original = grid_prefixes.share
        with (
            self.stream() as w,
            patch.object(grid_prefixes, "share", wraps=original) as calls,
        ):
            for _ in range(3):
                w.append(self.frames, self.coords)
            payloads = [call.args[2] for call in calls.call_args_list]
        self.assertEqual(len(payloads), 3)
        with GridFollower(self.path) as r:
            for start, video, side in payloads:
                row = r.db.execute(
                    "SELECT video,side FROM payload WHERE start=?", (start,)
                ).fetchone()
                self.assertEqual(grid_prefixes.restore(r.db, *row), (video, side))

    def test_abort_and_missing_dictionary_entry(self):
        with self.stream("sparse-steps") as w:
            w.db.execute(
                "CREATE TEMP TRIGGER fail BEFORE INSERT ON payload BEGIN SELECT RAISE(ABORT,'failed'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                w.append(self.frames, self.coords)
            self.assertEqual(
                w.db.execute("SELECT count(*) FROM grid_prefixes").fetchone(), (0,)
            )
            w.db.execute("DROP TRIGGER fail")
            w.append(self.frames, self.coords)
            w.db.execute("DELETE FROM grid_prefixes")
            w.db.commit()
        with GridFollower(self.path) as r, self.assertRaises(OSError):
            r.recall(0)

    def test_old_stream_remains_appendable(self):
        with (
            patch.object(grid_prefixes, "CODECS", ()),
            self.stream("sparse-steps") as w,
        ):
            w.append(self.frames, self.coords)
        with self.stream("sparse-steps") as w:
            self.assertIsNone(w.shared_codec)
            w.append(self.frames, self.coords)
        with GridFollower(self.path) as r:
            for t in range(8):
                np.testing.assert_array_equal(r.recall(t), self.frames[t % 4])

    def test_journal_reference_and_damaged_prefix(self):
        with GridJournal(self.path, (64, 128), (1, 2), codec="sparse-motion") as g:
            for _ in range(2):
                g.append([({}, [])] * 4, self.frames, self.coords)
            self.assertEqual(
                g.db.execute("SELECT video FROM payload WHERE start=4").fetchone(), (0,)
            )
            with GridSnapshot(self.path) as r:
                np.testing.assert_array_equal(r.grid.recall(7), self.frames[-1])
            g.db.execute("UPDATE grid_prefixes SET data=zeroblob(length(data))")
            g.db.commit()
        with GridSnapshot(self.path) as r, self.assertRaises(OSError):
            r.grid.recall(7)

    def test_dictionary_limit_and_byte_exact_restoration(self):
        with self.stream("sparse-steps") as w:
            for i in range(22):
                prefix = i.to_bytes(8, "little")
                side = len(prefix).to_bytes(4, "little") + prefix + b"remaining"
                _, v, s = grid_prefixes.share(w.db, "sparse-steps", (0, b"", side))
                self.assertEqual(grid_prefixes.restore(w.db, v, s), (b"", side))
                self.assertEqual(bool(v), i < 16)
            self.assertEqual(
                w.db.execute("SELECT count(*) FROM grid_prefixes").fetchone(), (16,)
            )
