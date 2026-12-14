import json
import os
import unittest
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from tape.deck import SessionView, server, snapshot
from tape.personal import Personal
from tape.pins import pin


class Pins(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve()
        self.root = self.project / "private"
        self.path = self.project / "original.jsonl"
        self.quotes = [
            "I prefer green for the cover.",
            "Actually, I prefer blue for the cover.",
            "I no longer prefer blue for the cover.",
        ]
        self.path.write_text(
            "".join(
                json.dumps(
                    {
                        "type": "user",
                        "timestamp": f"2026-01-01T00:00:0{i}Z",
                        "cwd": str(self.project),
                        "message": {"content": text},
                    }
                )
                + "\n"
                for i, text in enumerate(self.quotes)
            )
        )
        self.view = SessionView(
            self.project, "library", {"claude": self.project}, review=True
        )
        self.events = snapshot([self.view])["events"][::-1]
        self.query = "What do I prefer for cover?"

    def save(self, i, clear=False):
        args = (
            self.view,
            self.root,
            self.events[i]["id"],
            "preference",
            "cover",
            clear,
        )
        card = pin(*args)
        return pin(*args, approval=card["approval"])

    def test_fresh_reader_and_withdrawal(self):
        self.assertEqual(self.save(1), {"added": 1, "current": True})
        self.assertEqual(self.save(1), {"added": 0, "current": True})
        self.assertEqual(self.save(0), {"added": 1, "current": False})
        reader = Personal(self.root, "library")
        hit = reader.evidence(self.query)
        self.assertEqual(hit["source"], self.events[1]["source"])
        self.assertEqual(hit["value"], self.quotes[1])
        self.assertFalse(Personal(self.root, "work").context(self.query))
        self.assertEqual(
            reader.comparison(self.query)["previous"]["value"], self.quotes[0]
        )
        self.assertEqual(self.save(2, True), {"added": 1, "current": False})
        self.assertFalse(reader.context(self.query))
        self.assertEqual(
            reader.evidence(self.query, at=hit["source"]["timestamp"]), hit
        )

    def test_stale_or_modified_preview(self):
        key = self.events[0]["id"]
        args = (self.view, self.root, key, "preference")
        card = pin(*args, "cover")
        self.assertFalse(self.root.exists())
        with self.assertRaises(ValueError):
            pin(*args, "binding", approval=card["approval"])
        with self.assertRaises(ValueError):
            pin(*args, "cover", clear=True, approval=card["approval"])
        stamp = self.path.stat()
        self.path.write_text(self.path.read_text().replace("green", "white"))
        os.utime(self.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with self.assertRaises(ValueError):
            pin(*args, "cover", approval=card["approval"])
        self.assertFalse(self.root.exists())

    def test_only_enabled_and_authorized(self):
        payload = {
            "scope": "library",
            "key": self.events[1]["id"],
            "kind": "preference",
            "topic": "cover",
            "clear": False,
        }
        for root in [None, self.root]:
            with server([self.view], pin_root=root) as http:
                worker = Thread(target=http.serve_forever, args=(0.01,))
                worker.start()

                def post(path, body, auth=True):
                    conn = HTTPConnection(*http.server_address, timeout=3)
                    try:
                        conn.request(
                            "POST",
                            path,
                            json.dumps(body),
                            {"Authorization": "Bearer " + http.key} if auth else {},
                        )
                        response = conn.getresponse()
                        return response.status, response.read()
                    finally:
                        conn.close()

                try:
                    self.assertEqual(post("/pin-preview", payload, False)[0], 403)
                    code, data = post("/pin-preview", payload)
                    if root is None:
                        self.assertEqual(code, 404)
                        continue
                    self.assertEqual(code, 200)
                    self.assertEqual(post("/pin", payload)[0], 409)
                    approved = payload | {"approval": json.loads(data)["approval"]}
                    self.assertEqual(
                        post("/pin", approved | {"quote": "injected"})[0], 409
                    )
                    self.assertFalse(root.exists())
                    self.assertTrue(json.loads(post("/pin", approved)[1])["current"])
                finally:
                    http.shutdown()
                    worker.join()
