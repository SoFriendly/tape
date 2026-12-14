import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np

from tape import Tape
from tape.shared import GridServer


class SharedGridTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "grid"
        tape = Tape(255)
        origins = np.zeros((5, 1, 2, 2), dtype=int)
        origins[1:, 0, 0, 0] = 100
        for t in range(5):
            grid = np.full((64, 128), t + 25, dtype=np.uint8)
            grid[:, :64] = t
            tape.record(grid)
        tape.save_indexed(path, codec="aligned", interval=2, origins=origins)
        self.reader = Tape.open(path)
        self.addCleanup(self.reader.close)
        self.agents = {
            "left": {"token": secrets.token_hex(32), "mode": "read", "views": [[0, 0]]},
            "both": {
                "token": secrets.token_hex(32),
                "mode": "read",
                "views": [[0, 0], [0, 1]],
                "through": 2,
            },
        }

    def serve(self):
        server = GridServer(self.reader, self.agents)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def request(agent, path="observe", **args):
            token = self.agents[agent]["token"] if agent else "unauthorized"
            req = Request(
                f"http://127.0.0.1:{server.server_port}/v1/{path}",
                json.dumps({"x": 1, "y": 1, **args}).encode(),
                {
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                },
            )
            with urlopen(req, timeout=5) as r:
                return json.load(r)["observation"]

        return request

    def test_last_authorized_sighting(self):
        call = self.serve()
        self.assertIsNone(call("left"))
        self.assertEqual(self.reader.decoded_frames, 0)
        self.assertEqual(
            call("left", mode="last"),
            {"turn": 0, "reports": [{"row": 0, "column": 0, "label": 0}]},
        )
        self.assertEqual(
            call("both", turn=0)["reports"],
            [{"row": 0, "column": 0, "label": 0}, {"row": 0, "column": 1, "label": 25}],
        )
        self.assertEqual(call("both")["turn"], 2)
        self.assertIsNone(call("left", turn=2))
        self.assertEqual(call("left", x=101)["turn"], 4)

    def test_invalid_access(self):
        call = self.serve()
        for who, op, body, status in [
            (None, "observe", {}, 401),
            ("left", "recall", {}, 404),
            ("left", "remember", {}, 404),
            ("left", "fact", {}, 404),
            ("left", "picture", {}, 404),
            ("both", "observe", {"turn": 3}, 400),
            ("both", "observe", {"turn": False}, 400),
            ("left", "observe", {"mode": "all"}, 400),
            ("left", "observe", {"name": "both"}, 400),
            ("left", "observe", {"allowed": True}, 400),
            ("left", "observe", {"views": [[0, 1]]}, 400),
        ]:
            with self.assertRaises(HTTPError) as exc:
                call(who, op, **body)
            self.assertEqual(exc.exception.code, status)
        self.assertEqual(self.reader.decoded_frames, 0)

    def test_concurrent_cursor(self):
        call = self.serve()

        def lookup(t):
            if t % 2:
                return call("both")["reports"][0]["label"]
            return call("left", x=101)["reports"][0]["label"]

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(lookup, range(48))), [4, 27] * 24)

    def test_bad_permissions(self):
        for settings in [
            {"mode": "write"},
            {"views": None},
            {"views": []},
            {"views": [[False, 0]]},
            {"views": [[0, 2]]},
            {"through": 5},
            {"through": True},
            {"unknown": 0},
        ]:
            with self.assertRaises(ValueError):
                GridServer(self.reader, {"a": self.agents["left"] | settings})
