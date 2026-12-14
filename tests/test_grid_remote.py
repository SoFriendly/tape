import secrets
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase

import numpy as np

from tape import Tape
from tape.grid_remote import SnapshotServer, open_snapshot


class RemoteTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "grid"
        self.frames = np.random.default_rng(12).integers(
            0, 6, (11, 64, 128), dtype=np.uint8
        )
        tape = Tape()
        for frame in self.frames:
            tape.record(frame)
        tape.save_indexed(self.path, codec="motion", quality=40, interval=3)
        self.source = Tape.open(self.path)
        self.addCleanup(self.source.close)
        self.token = secrets.token_hex(32)
        self.config = {"mode": "read", "token": self.token, "full_archive": True}

    def serve(self):
        server = SnapshotServer(self.source, {"a": self.config})
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def test_permissions_and_version(self):
        for change in (
            {"views": [[0, 0]]},
            {"through": 2},
            {"mode": "write"},
            {"full_archive": False},
        ):
            with self.assertRaisesRegex(ValueError, "full archive"):
                SnapshotServer(self.source, {"a": {**self.config, **change}})
        server = self.serve()
        with self.assertRaisesRegex(ValueError, "401"):
            open_snapshot(server.server_port, "invalid")
        for tag, status in [('"other"', 412), (server.tag, 416)]:
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                conn.request(
                    "GET",
                    "/archive",
                    headers={
                        "Authorization": "Bearer " + self.token,
                        "If-Match": tag,
                        "Range": "bytes=0-9",
                    },
                )
                self.assertEqual(conn.getresponse().status, status)
            finally:
                conn.close()

    def test_concurrent_pinned_reads(self):
        server = self.serve()
        self.path.unlink()
        self.path.write_bytes(b"changed")

        def read(turn):
            with open_snapshot(server.server_port, self.token) as reader:
                self.assertEqual(reader.decoded_frames, 0)
                np.testing.assert_array_equal(reader.recall(turn), self.frames[turn])
                return reader.decoded_frames

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(read, range(11))), [3] * 9 + [2] * 2)
        self.assertEqual(self.source.decoded_frames, 0)
