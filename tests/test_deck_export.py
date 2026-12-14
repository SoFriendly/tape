import json
import threading
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import deck, deck_history, portable
from tape import transcripts as tr
from tape.deck_export import Preview


class Sharing(TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.user))
        home = self.home = self.user / ".local/share/tape-studio"
        home.mkdir(parents=True)
        (home / "personal.json").write_text("{}")
        (home / "setup.json").write_text('{"mode":"personal","full_history":true}')
        (home / "projects.json").write_text("{}")
        self.archive = tr.archive_path(self.user)
        rows = []

        def add(n, text, root="/private/company", sid="private-session", role="user"):
            original = json.dumps(
                {"payload": {"content": text}, "private": "source-only"}
            )
            rows.append(
                tr.turn(root, "codex", sid, n, 1743000000 + n, role, text, original)
            )

        add(0, "Hello <script>alert(1)</script> /private/company\nAPI_KEY=secretXYZ")
        add(1, "private command", role="tool_call")
        add(2, "hidden-instructions", role="system")
        add(3, "OtherFolder", root="/private/company/sub")
        add(4, "a " * 5200 + "last word")
        add(5, "DifferentChat", sid="second")
        add(6, "NoRoot", root="", sid="third")
        add(
            7,
            [
                {"type": "text", "text": "Visible block"},
                {"type": "thinking", "thinking": "private-thought"},
                {"type": "tool_use", "input": "private-tool"},
            ],
            role="assistant",
        )
        with tr.connect(self.archive, write=True) as db:
            tr.append(db, rows)
            self.pages = [
                r[0] for r in db.execute("SELECT sha256 FROM turns ORDER BY id")
            ]
        info = deck_history.browse(home, {"action": "overview"})
        self.projects = {p["name"]: p["id"] for p in info["projects"]}

    def prepare(self, **kw):
        obj = Preview(self.home, **kw)
        self.addCleanup(obj.close)
        return obj

    def test_catalog_name_wins_and_other_folders_stay_separate(self):
        (self.home / "projects.json").write_text(
            json.dumps({"company": "/private/company"})
        )
        with tr.connect(self.archive, write=True) as db:
            tr.append(
                db,
                [
                    tr.turn(
                        str(self.user / "old/company"),
                        "codex",
                        "old",
                        0,
                        None,
                        "user",
                        "OldFolder",
                        "{}",
                    ),
                    tr.turn(
                        "/work/app/company",
                        "codex",
                        "nested",
                        0,
                        None,
                        "user",
                        "NestedFolder",
                        "{}",
                    ),
                ],
            )
        info = deck_history.browse(self.home, {"action": "overview"})
        choices = {p["name"]: p["id"] for p in info["projects"]}
        self.assertEqual(choices["company"], self.projects["company"])
        self.assertIn("company · ~/old", choices)
        self.assertIn("company · /work/app", choices)
        text = self.prepare(folder=choices["company"]).download("txt").read_text()
        self.assertIn("DifferentChat", text)
        for other in ("OldFolder", "NestedFolder", "OtherFolder"):
            self.assertNotIn(other, text)

    def test_single_copy_frozen_masked_and_searchable(self):
        preview = self.prepare(pages=[self.pages[0], self.pages[4]])
        self.assertEqual(preview.stats["sessions"], 1)
        info = preview.review()
        self.assertTrue(info["more"])
        self.assertIn("last word", str(preview.review(**info["more"])))
        with tr.connect(self.archive, write=True) as db:
            tr.append(
                db,
                [
                    tr.turn(
                        "/private/company",
                        "codex",
                        "private-session",
                        8,
                        None,
                        "user",
                        "FutureTurn",
                        "{}",
                    )
                ],
            )
        text = preview.download("txt").read_text()
        self.assertIn("Visible block", text)
        self.assertIn("[REDACTED]", text)
        page = preview.download("html").read_text()
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertIn("default-src 'none'", page)
        copy = preview.download("cart")
        self.assertEqual(portable.projects(copy), ["project-1"])
        with tr.connect(copy) as db:
            items = [tr.checked(r) for r in db.execute("SELECT * FROM turns")]
            self.assertTrue(all(r["original"] == "{}" for r in items))
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM search WHERE search MATCH 'Hello'"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM search WHERE search MATCH 'secretXYZ'"
                ).fetchone()[0],
                0,
            )
        for marker in (
            "OtherFolder",
            "DifferentChat",
            "NoRoot",
            "secretXYZ",
            "private command",
            "source-only",
            "private-session",
            "/private/company",
            "FutureTurn",
            "hidden-instructions",
            "private-thought",
            "private-tool",
        ):
            self.assertNotIn(marker, text + page + str(items))

    def test_project_and_multi_selection(self):
        p = self.prepare(folder=self.projects["company"], tools=True)
        self.assertEqual(p.stats["sessions"], 2)
        text = p.download("txt").read_text()
        self.assertIn("private command", text)
        self.assertIn("DifferentChat", text)
        self.assertNotIn("OtherFolder", text)
        self.assertNotIn("hidden-instructions", text)
        m = self.prepare(pages=[self.pages[3], self.pages[5]])
        self.assertEqual(m.stats["projects"], 2)
        self.assertNotIn("Hello", m.download("txt").read_text())
        for invalid in (
            {"pages": []},
            {"folder": self.projects["Unassigned"]},
            {"folder": self.projects["company"], "pages": [self.pages[0]]},
            {"pages": ["bogus"]},
        ):
            with self.assertRaises(ValueError):
                self.prepare(**invalid)
        with tr.connect(self.archive, write=True) as db, db:
            db.execute("UPDATE turns SET page=X'00' WHERE id=5")
        with self.assertRaises(ValueError):
            self.prepare(pages=[self.pages[0]])

    def test_owner_only_explicit_download(self):
        with deck.server([], owner_home=self.home) as server:
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:

                def post(action, status=200, auth=True, **kw):
                    c = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                    c.request(
                        "POST",
                        "/conversation-export",
                        json.dumps(dict(action=action, **kw)),
                        {"Authorization": "Bearer " + (server.key if auth else "")},
                    )
                    response = c.getresponse()
                    data = response.read()
                    c.close()
                    self.assertEqual(response.status, status)
                    return data

                post("prepare", 403, False, pages=self.pages[:1])
                result = json.loads(post("prepare", pages=self.pages[:1]))
                token = result["token"]
                post("download", 409, token=token, format="html")
                post("download", 409, token="bad", confirmed=True, format="txt")
                self.assertIn(
                    b"Hello",
                    post("download", token=token, confirmed=True, format="txt"),
                )
                path = server.export.path
                post("close", token=token)
                self.assertFalse(path.exists())
                post("review", 409, token=token)
                (self.home / "setup.json").write_text("{}")
                post("prepare", 404, pages=self.pages[:1])
                server.owner_home = None
                post("prepare", 404, pages=self.pages[:1])
            finally:
                server.shutdown()
                t.join()

    def test_recipient_reads_sanitized_copy_via_mcp(self):
        import asyncio
        import os
        import sys

        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        copy = self.prepare(pages=self.pages[:1]).download("cart")

        async def check():
            params = StdioServerParameters(
                command=sys.executable,
                args=[
                    "-I",
                    "-m",
                    "tape.mcp_server",
                    "--archive",
                    str(copy),
                    "--personal-project",
                    "project-1",
                ],
                env={"HOME": str(copy.parent), "PATH": os.environ["PATH"]},
                cwd=copy.parent,
            )
            async with (
                stdio_client(params) as streams,
                ClientSession(*streams) as client,
            ):
                await client.initialize()
                self.assertNotIn(
                    "personal_append",
                    {t.name for t in (await client.list_tools()).tools},
                )
                hits = (
                    await client.call_tool(
                        "personal_search", {"scope": "project", "query": "Hello"}
                    )
                ).structuredContent["hits"]
                self.assertEqual(len(hits), 1)
                read = (
                    await client.call_tool(
                        "page_read", {"scope": "project", "page_id": hits[0]["page_id"]}
                    )
                ).structuredContent
                self.assertIn("Hello", read["text"])
                self.assertNotIn("secretXYZ", str(read))

        asyncio.run(check())
