import json
import secrets
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Thread
from urllib.error import HTTPError

from tape.feed import Reader, connect
from tape.live import LiveTape
from tape.shared import SharedServer


class FeedTest(unittest.TestCase):
    def test_subscribe(self):
        tokens = [secrets.token_hex(32) for _ in range(3)]
        agents = {
            name: {"token": token, "mode": "read" if name == "observer" else "write"}
            for name, token in zip(("one", "two", "observer"), tokens, strict=True)
        }
        with LiveTape(codec="zstd") as tape, SharedServer(tape, agents) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            port = server.server_port

            def publish(i):
                with connect(
                    port,
                    tokens[i % 2],
                    "remember",
                    {"concepts": ["other" if i == 0 else "job"], "value": {"n": i}},
                ) as r:
                    return json.load(r)["id"]

            try:
                for token, op, body, status in [
                    ("wrong", "stream", {}, 401),
                    (tokens[2], "remember", {}, 403),
                    (tokens[2], "stream", {"limit": 0}, 400),
                ]:
                    with self.assertRaises(HTTPError) as error:
                        connect(port, token, op, body)
                    self.assertEqual(error.exception.code, status)
                    error.exception.close()
                with (
                    connect(
                        port, tokens[2], "stream", {"concept": "job", "limit": 1}
                    ) as a,
                    connect(port, tokens[0], "stream", {}) as b,
                ):
                    for stream in (a, b):
                        self.assertEqual(json.loads(stream.readline())["records"], [])
                    first = publish(0)
                    self.assertEqual(
                        json.loads(b.readline())["records"][0]["id"], first
                    )
                    with ThreadPoolExecutor(2) as pool:
                        ids = sorted(pool.map(publish, [1, 2]))
                    pages = [json.loads(a.readline()) for _ in ids]
                    records = [page["records"][0] for page in pages]
                    self.assertEqual([r["id"] for r in records], ids)
                    self.assertEqual({r["agent"] for r in records}, {"one", "two"})
                    self.assertEqual(
                        json.loads(b.readline())["records"][0]["id"], ids[0]
                    )
                last = publish(3)
                client = Reader(port, tokens[2])
                self.assertEqual(
                    client.recall(id=last, fields=["n"])["value"], {"n": 3}
                )
                with self.assertRaises(KeyError):
                    client.recall(id=last + 1)
                cursor = pages[-1]["cursor"]
                with connect(port, tokens[2], "stream", {"cursor": cursor}) as r:
                    self.assertEqual(
                        [x["id"] for x in json.loads(r.readline())["records"]], [last]
                    )
                cursor["stream"] = "different"
                with connect(port, tokens[2], "stream", {"cursor": cursor}) as r:
                    self.assertEqual(json.loads(r.readline())["status"], "reset")
                    self.assertEqual(r.readline(), b"")
            finally:
                server.shutdown()
                thread.join()
