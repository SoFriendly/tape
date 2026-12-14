import asyncio
import io
import json
import os
import shlex
import sys
import threading
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tape import auto_attempts, deck, deck_history
from tape import shared_carts as shared
from tape import transcripts as tr
from tape.deck_export import Preview


class SharedCarts(TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.user))
        self.home = self.user / ".local/share/tape-local"
        self.home.mkdir(parents=True)
        (self.home / "personal.json").write_text('{"codex":true}')
        (self.home / "setup.json").write_text('{"full_history":true}')
        self.projects = {
            "work": str(self.user / "work"),
            "other": str(self.user / "other"),
        }
        (self.home / "projects.json").write_text(json.dumps(self.projects))
        self.archive = tr.archive_path(self.user)
        rows = []
        for index, (project, role, text) in enumerate(
            [
                ("work", "user", "Try the eight second timeout"),
                ("work", "assistant", "The check failed."),
                (
                    "work",
                    "user",
                    "Retries doubled on slow connections. Revert that.\nAPI_KEY=doNotEchoThis",
                ),
                ("work", "tool_result", "hidden tool output"),
                ("other", "user", "Different project"),
            ]
        ):
            rows.append(
                tr.turn(
                    self.projects[project],
                    "claude",
                    project,
                    index,
                    1743000000 + index,
                    role,
                    text,
                    json.dumps({"message": {"content": text}}),
                )
            )
        with tr.connect(self.archive, write=True) as db:
            tr.append(db, rows)
            self.pages = [
                r[0] for r in db.execute("SELECT sha256 FROM turns ORDER BY id")
            ]
            self.folder = deck_history._projects(db, self.home)[self.projects["work"]][
                "id"
            ]
        trace = auto_attempts.Trace("claude", "private-sid", self.projects["work"])
        trace.ts = 1743000001
        trace.edit("sync.py", "timeout=4", "timeout=8")
        trace.turn = 2
        trace.tool("Bash", {"command": "pytest"}, "1 failed in 0.2s", False)
        trace.prompt("retries doubled. revert that")
        trace.turn = 3
        trace.edit("sync.py", "timeout=8", "timeout=4")
        auto_attempts.save(self.user, trace)

    def export(self, **args):
        obj = Preview(self.home, **args)
        self.addCleanup(obj.close)
        return obj

    def incoming(self, file):
        data = file.read_bytes()
        obj = shared.Incoming(io.BytesIO(data), len(data))
        self.addCleanup(obj.close)
        return obj

    def accept(self, obj, **extra):
        return obj.accept(
            self.home,
            **(
                {
                    "token": obj.token,
                    "scope": "work",
                    "project": "project-1",
                    "contributor": "Justin",
                    "confirmed": True,
                }
                | extra
            ),
        )

    def test_review_then_add_read_and_remove(self):
        default = self.export(folder=self.folder)
        self.assertEqual(default.stats["experiments"], 0)
        preview = self.export(folder=self.folder, sender="Justin", experiments=True)
        self.assertEqual(preview.stats["experiments"], 3)
        text = preview.download("txt").read_text()
        self.assertIn("User reported retries doubled", text)
        for secret in (
            "private-sid",
            "hidden tool output",
            "doNotEchoThis",
            "Different project",
        ):
            self.assertNotIn(secret, text)
        obj = self.incoming(preview.path)
        self.assertEqual(obj.preview()["sender"], "Justin")
        for args in [
            {"confirmed": False},
            {"token": "x"},
            {"project": "project-2"},
            {"contributor": "../test"},
        ]:
            with self.assertRaises(ValueError):
                self.accept(obj, **args)
        self.assertFalse(shared.inventory(self.home))
        before = self.archive.read_bytes()
        keys = self.accept(obj)
        self.assertEqual(keys, self.accept(self.incoming(preview.path)))
        self.assertEqual(len(shared.inventory(self.home)), 1)
        with self.assertRaises(ValueError):
            self.accept(obj, contributor="Somebody else")
        self.assertFalse(shared.inventory(self.home, scope="other"))
        with self.assertRaises(FileNotFoundError):
            shared.read(self.home, cart=keys["cart"], scope="other")
        self.assertEqual(
            len(shared.read(self.home, **keys, role="experiment")["hits"]), 3
        )
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertEqual(self.export(folder=self.folder).stats["turns"], 3)
        shared.manage(self.home, dict(action="remove", confirmed=True, **keys), None)
        self.assertEqual(shared.inventory(self.home), [])
        self.assertTrue(preview.path.is_file())

    def test_legacy_multifolder_and_untrusted_data(self):
        preview = self.export(pages=[self.pages[0], self.pages[-1]])
        with tr.connect(preview.path, write=True, existing=True) as db, db:
            db.execute("DROP TABLE shared_export")
            db.execute(
                "INSERT INTO search(rowid,text,original) VALUES(999,'Injected','Injected')"
            )
        copy = self.incoming(preview.path)
        self.assertEqual(len(copy.projects), 2)
        keys = self.accept(copy)
        for query in ["Injected", "Different project"]:
            self.assertFalse(shared.read(self.home, **keys, query=query)["hits"])
        self.assertEqual(len(shared.read(self.home, **keys)["hits"]), 3)
        with self.assertRaises(ValueError):
            self.incoming(self.archive)
        with tr.connect(preview.path, write=True, existing=True) as db, db:
            db.execute("UPDATE turns SET sha256='bad'")
        with self.assertRaises(ValueError):
            self.incoming(preview.path)
        with self.assertRaises(ValueError):
            self.export(pages=self.pages[:1], experiments=True)
        with self.assertRaises(ValueError):
            shared.Incoming(io.BytesIO(), shared.MAX_UPLOAD + 1)

    def test_owner_http_and_fresh_mcp(self):
        data = self.export(
            folder=self.folder, experiments=True, sender="Justin"
        ).path.read_bytes()
        self.archive.unlink()
        (self.home / "setup.json").write_text('{"full_history":false}')
        with deck.server([], owner_home=self.home) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def post(body, code=200, key=True):
                headers = {"Authorization": "Bearer " + (server.key if key else "")}
                if isinstance(body, bytes):
                    headers["Content-Type"] = "application/octet-stream"
                else:
                    body = json.dumps(body)
                c = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                c.request("POST", "/shared-carts", body, headers)
                response = c.getresponse()
                result = response.read()
                c.close()
                self.assertEqual(response.status, code)
                if code == 200:
                    return json.loads(result)

            try:
                post(data, 403, False)
                post(b"invalid", 409)
                info = post(data)
                req = {
                    "action": "add",
                    "token": info["token"],
                    "scope": "work",
                    "project": "project-1",
                    "contributor": "Justin",
                    "confirmed": True,
                }
                keys = post(req)
                post(req, 409)
                self.assertEqual(len(post({"action": "list"})["carts"]), 1)
                asyncio.run(self.mcp(keys))
                post(dict(action="remove", confirmed=True, **keys))
                self.assertFalse(self.archive.exists())
                server.owner_home = None
                post(data, 404)
            finally:
                server.shutdown()
                thread.join()

    async def mcp(self, keys):
        launcher = self.home / "run"
        cmd = [sys.executable, "-m", "tape.studio", str(self.home)]
        launcher.write_text("#!/bin/sh\nexec " + shlex.join(cmd) + ' "$@"\n')
        launcher.chmod(0o700)
        for mode, agent in [
            ("serve", "codex"),
            ("serve", "hermes"),
            ("serve-readonly", "codex"),
        ]:
            config = StdioServerParameters(
                command=cmd[0],
                args=[*cmd[1:], mode, agent],
                env={
                    "HOME": str(self.user),
                    "PATH": os.environ["PATH"],
                    "PYTHONPATH": str(Path(tr.__file__).parents[1]),
                },
            )
            async with (
                stdio_client(config) as streams,
                ClientSession(*streams) as session,
            ):
                await session.initialize()
                tools = {item.name for item in (await session.list_tools()).tools}
                if mode == "serve-readonly" or agent == "hermes":
                    self.assertNotIn("shared_history", tools)
                    continue
                self.assertIn("shared_history", tools)

                async def read(**args):
                    return (
                        await session.call_tool("shared_history", args)
                    ).structuredContent

                copies = await read(contributor="justin")
                self.assertEqual(copies["carts"][0]["cart"], keys["cart"])
                result = await read(**keys, role="experiment", query="failed")
                self.assertIn("check failed", result["hits"][0]["excerpt"])
                result = await read(**keys, role="user", query="retries")
                page = await read(
                    **keys, page_id=result["hits"][0]["page_id"], max_chars=7
                )
                self.assertEqual(page["text"], "Retries")
                self.assertEqual(page["next_offset"], 7)
                self.assertTrue(page["previous_page_id"])
                self.assertNotIn("doNotEchoThis", str(result))
