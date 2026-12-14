import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from tape.campaign import Campaign
from tape.grid_stream import GridFollower, GridStream
from tape.recall import Reader
from tape.shared import GridServer
from tape.sightings import ask_map, event_context


class StreamTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "grid.sqlite"
        self.frames = np.random.default_rng(42).integers(
            256, size=(3, 64, 128), dtype=np.uint8
        )
        self.pos = np.zeros((3, 1, 2, 2), dtype=int)

    def writer(self, codec="aligned"):
        return GridStream(self.path, (64, 128), (1, 2), codec=codec)

    def test_single_camera_map(self):
        with (
            GridStream(self.path, (64, 128), (1, 1), codec="aligned") as writer,
            GridFollower(self.path) as reader,
        ):
            self.assertIsNone(reader.last_seen(2, 4))
            positions = self.pos[:, :, :1].copy()
            positions[0] = (-2, 3)
            positions[1:] = 100
            writer.append(self.frames, positions)
            self.assertIsNone(reader.observed_at(2, 4, 2))
            self.assertEqual(reader.decoded_frames, 0)
            result, _ = ask_map(
                reader, "Last sighting at (2,4)?", model=lambda _: ("last", 1)
            )
            self.assertEqual(
                result["observation"], {"turn": 0, "label": int(self.frames[0, 1, 4])}
            )
            writer.append(self.frames[:1], positions[:1])
            self.assertEqual(reader.last_seen(2, 4)[0], 3)
            self.assertEqual(reader.last_seen(2, 4, at_or_before=2)[0], 0)

    def test_event_context(self):
        campaign = Campaign()
        for turn in range(3):
            campaign.record(
                {"hp": 8 - turn}, [{"action": "look", "player": f"look #{turn}"}]
            )
        reader = Reader(campaign, ["look"])
        args = {"action": "look"}

        def choose(tools, question, *, force_single):
            return tools[0].name, args, 21

        with (
            GridStream(self.path, (64, 128), (1, 1), codec="aligned") as w,
            GridFollower(self.path) as r,
        ):

            def query(question):
                return event_context(reader, r, question, 3, 9, choose=choose)

            with self.assertRaises(ValueError):
                query("What did I type?")
            positions = self.pos[:, :, :1].copy()
            positions[1] = 100
            w.append(self.frames, positions)
            record = query("What did I type the second time I looked?")["record"]
            self.assertEqual(
                record,
                {
                    "turn": 1,
                    "player_text": "look #1",
                    "state": {"hp": 7},
                    "observation": None,
                },
            )
            self.assertEqual(
                query("What did I type the last time I looked?")["record"][
                    "observation"
                ]["label"],
                self.frames[2, 9, 3],
            )
            self.assertEqual(
                query("What did I type when I looked?")["status"], "ambiguous"
            )
            args["action"] = "missing"
            self.assertEqual(query("What did I type?")["status"], "invalid")

    def test_live_permissions(self):
        agents = {
            name: {"mode": "read", "token": name * 32, "views": views}
            for name, views in [("a", [[0, 0]]), ("b", [[0, 1]])]
        }
        with (
            self.writer("motion") as w,
            GridFollower(self.path) as r,
            GridServer(r, agents) as server,
        ):
            self.assertIsNone(server.observe("a", x=0, y=0)["observation"])
            w.append(self.frames, self.pos)
            self.assertEqual(
                r.reports_at(0, 0, 2),
                {(0, 0): self.frames[2, 0, 0], (0, 1): self.frames[2, 0, 64]},
            )
            agents["b"]["through"] = 2
            with GridServer(r, agents) as pinned:
                self.pos[:, :, 0, :] = 200
                w.append(self.frames[:1], self.pos[:1])
                self.assertIsNone(server.observe("a", x=0, y=0)["observation"])
                self.assertEqual(r.decoded_frames, 3)
                self.assertEqual(
                    server.observe("a", x=0, y=0, mode="last")["observation"]["turn"], 2
                )
                self.assertEqual(
                    pinned.observe("b", x=0, y=0)["observation"]["turn"], 2
                )
                with self.assertRaises(ValueError):
                    pinned.observe("b", x=0, y=0, turn=3)
                self.assertEqual(
                    server.observe("b", x=0, y=0)["observation"]["turn"], 3
                )
                self.assertEqual(r.decoded_frames, 4)

    def test_commit_failure_reopen_and_competing_writer(self):
        with self.writer() as w, self.writer() as other, GridFollower(self.path) as r:
            w.append(self.frames, self.pos)
            with self.assertRaises(RuntimeError):
                other.append(self.frames, self.pos)
            w.db.execute(
                "CREATE TEMP TRIGGER fail BEFORE INSERT ON payload BEGIN SELECT RAISE(ABORT,'fail'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                w.append(self.frames, self.pos)
            self.assertEqual(len(r), 3)
        with self.writer() as w, GridFollower(self.path) as r:
            self.assertEqual(w.append(self.frames, self.pos), 3)
            self.assertEqual(r.last_reports(3, 4)[0], 5)
            w.db.execute("UPDATE blocks SET coords=zeroblob(1) WHERE start=3")
            w.db.commit()
            with self.assertRaises(OSError):
                r.last_reports(-50, -50)

    def test_inflight(self):
        with (
            self.writer() as w,
            GridFollower(self.path) as r,
            ThreadPoolExecutor(1) as pool,
        ):
            w.append(self.frames, self.pos)
            # Query on another thread between the index and payload inserts.
            observed = []

            def read_mid_commit():
                observed.append(pool.submit(r.last_reports, 2, 2).result(timeout=3)[0])
                return 0

            w.db.create_function("read_mid_commit", 0, read_mid_commit)
            w.db.execute(
                "CREATE TEMP TRIGGER probe BEFORE INSERT ON payload BEGIN SELECT read_mid_commit(); END"
            )
            w.append(self.frames, self.pos)
            self.assertEqual(observed, [2])
            self.assertEqual(r.last_reports(2, 2)[0], 5)

    def test_invalid(self):
        with self.writer() as w:
            for frames, coords in [
                (self.frames + 0.5, self.pos),
                (self.frames, self.pos + 2**31),
                (self.frames, self.pos[:1]),
            ]:
                with self.assertRaises(ValueError):
                    w.append(frames, coords)
            with self.assertRaises(ValueError):
                self.writer("xor")
