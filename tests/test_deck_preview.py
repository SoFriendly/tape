import json
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from tape.deck import server, snapshot
from tape.machines import views
from tape.studio import prompt_notes


class RecallPreview(TestCase):
    def test_hook_precedence(self):
        with (
            patch("tape.approved.prompt_note", return_value="quote") as approved,
            patch("tape.drive_projects.prompt_note", return_value="team") as drive,
        ):
            self.assertEqual(prompt_notes(None, {}), {"approved": "quote"})
            drive.assert_not_called()
            self.assertEqual(
                prompt_notes(None, {"prompt": "What did we decide as of 2026-01-31?"}),
                {"approved": "quote"},
            )
            drive.assert_not_called()
            approved.return_value = ""
            self.assertEqual(prompt_notes(None, {}), {"drive": "team"})

    def test_local_access_and_project_binding(self):
        folder = self.enterContext(TemporaryDirectory())
        home = Path(folder)
        (home / "projects.json").write_text(
            json.dumps({"story": "/story", "other": "/other"})
        )
        (home / "bench.json").write_text(json.dumps({"workspaces": ["/story"]}))
        scope = views(home, "Local")
        q = {
            "question": "What changed on the reader?",
            "scope": "story",
            "search": False,
        }

        def call(http, body, auth=True):
            conn = HTTPConnection(*http.server_address, timeout=3)
            try:
                headers = {"Authorization": "Bearer " + http.key} if auth else {}
                conn.request(
                    "POST", "/local-recall", body=json.dumps(body), headers=headers
                )
                res = conn.getresponse()
                self.assertEqual(res.getheader("Cache-Control"), "no-store")
                return res.status, res.read()
            finally:
                conn.close()

        self.assertTrue(all(p["preview_recall"] for p in snapshot(scope)["projects"]))
        self.assertFalse(
            any("preview_recall" in p for p in snapshot(list(scope))["projects"])
        )
        with server(scope) as http:
            thread = Thread(target=http.serve_forever, args=(0.01,))
            thread.start()
            try:
                self.assertEqual(call(http, q, False)[0], 403)
                for change in [
                    {"scope": "unknown"},
                    {"search": 1},
                    {"cwd": "/other"},
                    {"question": " "},
                    {"question": "x" * 1201},
                ]:
                    self.assertEqual(call(http, q | change)[0], 400)
                archive = {
                    "aliases": {},
                    "sources": {"ref": {"speaker": "assistant", "session": "private"}},
                    "findings": [
                        {
                            "id": "test",
                            "sources": ["ref"],
                            "device": "demo",
                            "topic": "screen",
                            "controller": "LCD",
                            "sdk_link": "unknown",
                            "sdk_commit": None,
                        }
                    ],
                }
                with patch("tape.bench_evidence.load", return_value=archive) as load:
                    self.assertEqual(json.loads(call(http, q)[1]), {"notes": {}})
                    other = json.loads(
                        call(http, q | {"search": True, "scope": "other"})[1]
                    )
                    self.assertNotIn("bench", other)
                    load.assert_not_called()
                    found = json.loads(call(http, q | {"search": True})[1])
                    self.assertEqual(found["bench"]["catalog"][0]["id"], "test")
                    self.assertEqual(
                        found["bench"]["speaker_sources"],
                        {"test": {"assistant": ["ref"]}},
                    )
                    self.assertNotIn("private", str(found))
                http.sources = list(scope)
                self.assertEqual(call(http, q)[0], 404)
            finally:
                http.shutdown()
                thread.join()
