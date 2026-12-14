import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tape import portable
from tape import transcripts as tr
from tape.citations import EvidenceTrail
from tape.review import Findings


class Portable(TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.fresh = base / "new"
        self.fresh.mkdir()
        self.copy = self.fresh / "history.cart"
        self.root = "/old/demo"
        with TemporaryDirectory() as tmp:
            old = Path(tmp).resolve()
            with tr.connect(tr.archive_path(old), write=True) as db:
                tr.append(
                    db,
                    [
                        tr.turn(
                            self.root,
                            "claude",
                            "s",
                            0,
                            1700000000,
                            "user",
                            "keep the timeout\nBearer private-example",
                            "{}",
                        ),
                        tr.turn(
                            self.root,
                            "claude",
                            "s",
                            1,
                            1700000010,
                            "assistant",
                            "changed timeout",
                            "{}",
                        ),
                        tr.turn(
                            "/private",
                            "codex",
                            "x",
                            1,
                            1700000010,
                            "user",
                            "hidden timeout",
                            "{}",
                        ),
                    ],
                )
                self.secret = db.execute(
                    "SELECT sha256 FROM turns WHERE agent='codex'"
                ).fetchone()[0]
            tr.backup(old, self.copy)
        self.command = [
            sys.executable,
            "-I",
            "-m",
            "tape.mcp_server",
            "--archive",
            str(self.copy),
        ]
        self.env = {"HOME": str(self.fresh), "PATH": os.environ["PATH"]}

    def test_fresh_owner_handoff(self):
        listing = subprocess.check_output(
            [*self.command, "--list-projects"], env=self.env, cwd=self.fresh
        )
        self.assertEqual(json.loads(listing), [self.root, "/private"])

        async def exchange(*writer):
            params = StdioServerParameters(
                command=self.command[0],
                args=[*self.command[1:], "--personal-project", self.root, *writer],
                env=self.env,
                cwd=self.fresh,
            )
            async with stdio_client(params) as io, ClientSession(*io) as session:
                await session.initialize()
                tools = {t.name for t in (await session.list_tools()).tools}
                self.assertEqual("personal_append" in tools, bool(writer))
                trail = EvidenceTrail(session)

                async def call(name, **args):
                    return (await session.call_tool(name, args)).structuredContent

                scope = "project"
                found = await call(
                    "personal_search", query="timeout", cross_project=True
                )
                self.assertFalse(any(x["agent"] == "codex" for x in found["hits"]))
                self.assertNotIn("private-example", str(found))
                self.assertTrue(
                    (await call("page_read", scope=scope, page_id=self.secret))[
                        "unavailable"
                    ]
                )
                hit = await trail.call_tool(
                    "personal_seek",
                    {"query": "timeout", "role": "assistant", "scope": scope},
                )
                evidence = hit.structuredContent["before"]["page_id"]
                self.assertEqual(
                    [x["status"] for x in await trail.recheck()], ["matched", "matched"]
                )
                if writer:
                    note = {
                        "key": "decision-1",
                        "text": "timeout supported\nBearer synthetic-value",
                        "evidence": evidence,
                    }
                    reply = await call("personal_append", **note)
                    self.assertTrue(reply["created"])
                    self.assertEqual(
                        await call("personal_append", **note),
                        reply | {"created": False},
                    )
                    for changes in [
                        {"text": "different"},
                        {"key": "k2", "evidence": self.secret},
                    ]:
                        self.assertTrue(
                            (await call("personal_append", **(note | changes)))[
                                "unavailable"
                            ]
                        )
                else:
                    notes = await call(
                        "personal_search", query="supported", scope=scope, role="note"
                    )
                    (row,) = notes["hits"]
                    self.assertEqual(row["agent"], "note/second")
                    self.assertEqual(row["evidence_page_id"], evidence)
                    self.assertNotIn("synthetic-value", str(row))
                    self.assertIn(
                        "keep the timeout",
                        (
                            await call(
                                "page_read",
                                scope=scope,
                                page_id=row["evidence_page_id"],
                            )
                        )["text"],
                    )

        asyncio.run(exchange("--writer", "second"))
        asyncio.run(exchange())
        self.assertFalse((self.fresh / ".tape-private").exists())
        self.assertFalse((self.fresh / ".local").exists())
        with self.assertRaises((ValueError, sqlite3.Error)):
            Findings.load(self.copy, "demo")

    def test_writers_retry_in_parallel(self):
        def write(_):
            with tr.connect(self.copy, write=True, existing=True) as db:
                return portable.append_note(db, self.root, "sender", "key", "first")

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(write, range(8)))
        self.assertEqual(sum(r["created"] for r in results), 1)
        self.assertEqual(len({r["page_id"] for r in results}), 1)
        with tr.connect(self.copy) as db:
            self.assertEqual(db.execute("select count(*) from turns").fetchone()[0], 4)

    def test_reject_unknown_binding(self):
        for project, author in [
            ("/missing", None),
            ("", None),
            (self.root, "bad name"),
        ]:
            with self.assertRaises(ValueError):
                portable.server(self.copy, project, author)
        self.copy.chmod(0o644)
        with self.assertRaises(ValueError):
            portable.projects(self.copy)
