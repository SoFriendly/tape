import json
import unittest
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from tape.deck import SessionView, demo, server, snapshot
from tape.personal import Personal


class DeckTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_deck_demo_needs_no_setup(self):
        import sys
        from unittest.mock import patch

        from tape.ci import main

        with (
            patch.object(sys, "argv", ["tape", "deck", "--demo", "--no-browser"]),
            patch.object(Path, "home", return_value=self.root),
            patch("tape.onboarding.refresh") as refresh,
            patch("tape.deck.webbrowser.open") as browser,
            patch("tape.deck.HTTPServer.serve_forever", autospec=True) as serve,
            patch("builtins.print"),
        ):
            main()
            self.assertTrue(serve.call_args.args[0].demo)
            refresh.assert_not_called()
            browser.assert_not_called()
            self.assertFalse((self.root / ".local").exists())

    def test_time_and_privacy(self):
        p = Personal(self.root, "test")
        for i, (t, state) in enumerate(
            [
                (3, {"color": "orange"}),
                (1, {"color": "blue"}),
                (2, {"color": "blue"}),
                (4, {}),
                (5, {"x": 1}),
                (5, {"x": 2}),
            ]
        ):
            p.observe(
                "panel",
                state,
                agent=["Claude", "Codex"][i % 2],
                session_id="hidden-conversation",
                turn=i,
                timestamp=t,
            )
        files = {f: f.read_bytes() for f in p.root.glob("*.cart")}
        self.assertTrue(files)
        data = snapshot([p, Personal(self.root / "absent", "other")])
        self.assertEqual(data["missing"], ["other"])
        self.assertFalse((self.root / "absent").exists())
        self.assertNotIn("orange", json.dumps(data))
        self.assertNotIn("hidden-conversation", json.dumps(data))
        rows = data["events"]
        self.assertEqual(
            [r["status"] for r in rows],
            ["Tied", "Tied", "Cleared", "Changed", "Repeated", "Recorded"],
        )
        self.assertEqual(snapshot([p], rows[3]["id"]), {"fields": {"color": "orange"}})
        self.assertEqual(files, {f: f.read_bytes() for f in p.root.glob("*.cart")})

    def test_local_api(self):
        sources = demo(self.root)
        with server(sources, sample=True) as http:
            thread = Thread(target=http.serve_forever, args=(0.01,))
            thread.start()

            def get(path, **headers):
                conn = HTTPConnection(*http.server_address, timeout=3)
                try:
                    conn.request("GET", path, headers=headers)
                    res = conn.getresponse()
                    self.assertEqual(res.getheader("Cache-Control"), "no-store")
                    return res.status, res.read()
                finally:
                    conn.close()

            try:
                auth = {"Authorization": "Bearer " + http.key}
                self.assertEqual(get("/api")[0], 403)
                self.assertEqual(get("/api", Host="external.test", **auth)[0], 403)
                for asset in ["/", "/deck.css", "/deck.js"]:
                    self.assertEqual(get(asset)[0], 200)
                rows = json.loads(get("/api", **auth)[1])["events"]
                self.assertEqual(len(rows), 48)
                path = "/record/" + rows[0]["id"]
                self.assertEqual(get(path)[0], 403)
                self.assertEqual(
                    json.loads(get(path, **auth)[1])["fields"],
                    {"test_status": "passed"},
                )
                self.assertEqual(get("/worm", **auth)[0], 404)
            finally:
                http.shutdown()
                thread.join()

    def test_session_refresh_is_scoped_and_ephemeral(self):
        from unittest.mock import patch

        logs = self.root / "logs"
        logs.mkdir()
        view = SessionView(logs / "..", "work", {"codex": logs})
        path = logs / "private.jsonl"

        def event(kind, **kwargs):
            return {
                "type": "response_item",
                "timestamp": "2026-01-01T00:00:00Z",
                "payload": {"type": kind, "call_id": "a", **kwargs},
            }

        def session(cwd):
            return "".join(
                json.dumps(row) + "\n"
                for row in [
                    {"type": "session_meta", "payload": {"cwd": str(cwd)}},
                    event("custom_tool_call", name="exec", input="pytest --private"),
                    event(
                        "custom_tool_call_output",
                        output="confidential\n37 passed in 1.2s",
                    ),
                ]
            )

        path.write_text(session(self.root.resolve()) + session(logs.resolve()))
        other = SessionView(logs, "other", {"codex": logs})
        reports = snapshot([view, other])
        self.assertEqual(len(reports["events"]), 2)
        self.assertEqual(
            {e["scope"]: e["source"]["turn"] for e in reports["events"]},
            {"work": 2, "other": 5},
        )
        for text in ["private", "confidential", str(logs), '"passed"']:
            self.assertNotIn(text, json.dumps(reports))
        with patch("tape.deck.collect", side_effect=AssertionError):
            self.assertEqual(snapshot([view, other]), reports)
        key = reports["events"][0]["id"]
        self.assertEqual(snapshot([view, other], key)["fields"]["passed"], "37")
        with path.open("a") as stream:
            stream.write(session(self.root.resolve()).rstrip())
        self.assertEqual(len(snapshot([view])["events"]), 1)
        with path.open("a") as stream:
            stream.write("\n")
        self.assertEqual(len(snapshot([view])["events"]), 2)
        path.unlink()
        self.assertEqual(snapshot([view, other])["missing"], ["work", "other"])
        self.assertIsNone(snapshot([view, other], key))
        self.assertFalse(list(self.root.rglob("*.cart")))

    def test_private_review_search(self):
        project = self.root.resolve()
        logs = {"claude": project}
        path = project / "session.jsonl"
        texts = [
            "I tried copper for the fixture and it failed.",
            "Actually, we used brass.",
            "I prefer tea for breakfast.",
            "We chose brass for the fixture.",
        ]

        def message(text, **options):
            return (
                json.dumps(
                    {
                        "type": "user",
                        "timestamp": "2026-01-01T00:00:00Z",
                        "cwd": str(project),
                        "message": {"content": text},
                        **options,
                    }
                )
                + "\n"
            )

        path.write_text(
            "".join(message(t) for t in texts)
            + message("I prefer copper for fixtures.", type="assistant")
            + message("I want a burger.", isMeta=True)
            + message("I want my password changed.")
            + message("I tried wax.", cwd=str(project.parent))
        )
        self.assertFalse(snapshot([SessionView(project, "work", logs)])["events"])
        source = SessionView(project, "work", logs, review=True)
        with server([source]) as http:
            thread = Thread(target=http.serve_forever, args=(0.01,))
            thread.start()

            def request(path, body=None, auth=True):
                conn = HTTPConnection(*http.server_address, timeout=3)
                try:
                    headers = {"Authorization": "Bearer " + http.key} if auth else {}
                    conn.request(
                        "POST" if body is not None else "GET", path, body, headers
                    )
                    res = conn.getresponse()
                    return res.status, res.read()
                finally:
                    conn.close()

            try:
                _, overview = request("/api")
                self.assertNotIn(b"copper", overview)
                self.assertNotIn(b"fixture", overview)
                data = json.loads(overview)
                self.assertTrue(data["review"])
                self.assertEqual(len(data["events"]), 4)
                self.assertTrue(all(e["status"] == "Review" for e in data["events"]))
                self.assertEqual(request("/search", "copper", False)[0], 403)
                self.assertEqual(request("/search", " " * 8)[0], 400)
                self.assertEqual(request("/search", "x" * 513)[0], 400)
                self.assertEqual(request("/search", "password"), (200, b"[]"))
                code, ids = request("/search", "COPPER")
                self.assertEqual(code, 200)
                self.assertNotIn(b"fixture", ids)
                (key,) = json.loads(ids)
                self.assertEqual(
                    json.loads(request("/record/" + key)[1])["fields"],
                    {"user quote": texts[0]},
                )
                path.unlink()
                request("/api")
                self.assertEqual(request("/search", "copper"), (200, b"[]"))
            finally:
                http.shutdown()
                thread.join()

    def test_review_filters(self):
        from tape.review_quotes import candidate

        for text in [
            "I want a new API key.",
            "I want to use https://example.org",
            "I want this?",
            "I want " + ("a " * 300),
            "I tried something.\nI tried something else.",
            None,
        ]:
            self.assertIsNone(candidate(text))
        self.assertEqual(
            candidate("I no longer prefer tea for breakfast.")[0], "review.correction"
        )
        self.assertEqual(candidate("I tried a shorter route.")[0], "review.experiment")
        self.assertEqual(candidate("The switch failed.")[0], "review.failure")
