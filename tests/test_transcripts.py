import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from tape import transcripts as tr
from tape.review import Findings, archive_bytes

STAMP = "2026-01-01T00:00:00Z"
TEXT = "orchard café 🐝\n  two spaces\nBearer synthetic-test-value\nlast line\n"


class History(TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.a = str(self.user / "example")
        Path(self.a).mkdir()
        self.projects = {"one": self.a, "two": "/second"}
        self.path = tr.archive_path(self.user)
        self.logs = self.user / ".claude/projects/run.jsonl"
        self.logs.parent.mkdir(parents=True)
        self.row = {
            "type": "assistant",
            "timestamp": STAMP,
            "sessionId": "same",
            "cwd": self.a,
            "message": {"content": [{"type": "text", "text": TEXT}]},
        }
        self.logs.write_text(json.dumps(self.row) + "\n")

    def scan(self):
        return tr.scan(self.user, self.projects)

    def test_temporal_seek(self):
        with tr.connect(self.path, write=True) as db:

            def turn(i, role, text, root=self.a, sid="s", stamp=STAMP):
                return tr.turn(root, "codex", sid, i, stamp, role, text, "{}")

            tr.append(
                db,
                [
                    turn(2, "user", "timeout A"),
                    turn(4, "assistant", "first"),
                    turn(6, "user", "timeout B"),
                    turn(8, "tool_result", "failed one"),
                    turn(9, "user", "other", root="/second"),
                    turn(10, "user", "wrong", sid="other"),
                    turn(11, "user", "timeout C", stamp=None),
                    turn(20, "tool_result", "failed two"),
                    turn(23, "user", "timeout D", stamp="2026-01-03T00:00:00Z"),
                ],
            )

            def seek(**args):
                return tr.seek(db, self.projects, "one", neighbor_role="user", **args)

            first = seek(
                query="failed", occurrence=1, before=2, neighbor_query="timeout"
            )
            self.assertEqual(first["before"]["excerpt"], "timeout A")
            self.assertEqual(first["after"]["excerpt"], "timeout C")
            self.assertEqual(
                first["anchor"], seek(query="failed", occurrence=-2)["anchor"]
            )
            self.assertEqual(seek(query="failed")["anchor"]["turn_index"], 20)
            self.assertIsNone(seek(query="failed", occurrence=3)["anchor"])
            page = first["anchor"]["page_id"]
            limited = seek(page_id=page, as_of="2026-01-02")
            self.assertIsNone(limited["after"])
            self.assertEqual(limited["before"]["excerpt"], "timeout B")
            self.assertIsNone(seek(query="failed", before=0)["before"])
            for bad in [
                {"query": "failed", "occurrence": 0},
                {"page_id": page, "as_of": "2025-10-01"},
                {"page_id": page, "after": -1},
            ]:
                with self.assertRaises(ValueError):
                    seek(**bad)
            with self.assertRaises(ValueError):
                tr.seek(db, self.projects, "two", page_id=page)
            db.execute("UPDATE turns SET page=x'00' WHERE turn_index=6")
            with self.assertRaises(ValueError):
                seek(page_id=page)

    def test_five_providers(self):
        path = self.user / ".codex/sessions/c.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {"type": "session_meta", "payload": {"id": "same", "cwd": self.a}}
            )
            + "\n"
            + "".join(
                json.dumps({"type": "response_item", "timestamp": STAMP, "payload": p})
                + "\n"
                for p in [
                    {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "orchard apples"}],
                    },
                    {
                        "type": "function_call",
                        "name": "read",
                        "arguments": '{"path":"orchard"}',
                        "call_id": "a",
                    },
                    {
                        "type": "function_call_output",
                        "call_id": "a",
                        "output": "orchard!",
                    },
                ]
            )
        )
        path = (
            self.user
            / ".gemini/antigravity/brain/abc/.system_generated/logs/transcript.jsonl"
        )
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {
                    "cwd": "/second",
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "content": "orchard elsewhere",
                    "created_at": STAMP,
                }
            )
            + "\n"
        )
        path = self.user / tr.DB_ROOTS["hermes"]
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)
        db.executescript(
            "CREATE TABLE sessions(id,cwd);CREATE TABLE messages(id,session_id,timestamp,role,content);INSERT INTO messages VALUES(4,'same',2,'assistant','orchard reply');"
        )
        db.execute("INSERT INTO sessions VALUES('same',?)", (self.a,))
        db.commit()
        db.close()
        path = self.user / tr.DB_ROOTS["opencode"]
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)
        db.executescript("""CREATE TABLE session(id,directory);CREATE TABLE message(id,session_id,time_created,data);CREATE TABLE part(id,session_id,message_id,data);
    INSERT INTO message VALUES('m','same',2000,'{"role":"assistant"}');
    INSERT INTO part VALUES('p','same','m','{"type":"text","text":"orchard opencode"}');""")
        db.execute("INSERT INTO session VALUES('same',?)", (self.a,))
        db.commit()
        db.close()
        self.assertEqual(self.scan(), {"updated_turns": 7, "errors": 0})
        self.assertEqual(self.scan()["updated_turns"], 0)
        with tr.connect(self.path) as db:
            self.assertEqual(
                len(tr.search(db, self.projects, "orchard", "one")["hits"]), 6
            )
            hits = tr.search(db, self.projects, "orchard", cross_project=True)["hits"]
            self.assertEqual(
                {v["agent"] for v in hits},
                {"claude", "codex", "antigravity-app", "opencode", "hermes"},
            )
            self.assertEqual(
                {v["role"] for v in hits},
                {"user", "assistant", "tool_call", "tool_result"},
            )
            with self.assertRaises(ValueError):
                tr.search(db, self.projects, "orchard")
            with self.assertRaises(ValueError):
                tr.page_read(
                    db,
                    self.projects,
                    "two",
                    next(h["page_id"] for h in hits if h["scope"] == "one"),
                )

    def test_incremental_backup_and_corruption(self):
        self.scan()
        with self.logs.open("a") as f:
            f.write(json.dumps(self.row | {"message": {"content": "winter"}}) + "\n")
        self.assertEqual(self.scan()["updated_turns"], 1)
        copy = self.user / "copy.cart"
        tr.backup(self.user, copy)
        with self.assertRaises(FileExistsError):
            tr.backup(self.user, copy)
        self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
        with tr.connect(copy, write=True) as db:
            row = db.execute("select * from turns order by id").fetchone()
            self.assertEqual(
                tr.checked(row)["original"],
                self.logs.read_text().splitlines(keepends=True)[0],
            )
            self.assertEqual(tr.checked(row)["text"], TEXT)
            self.assertEqual(db.execute("select count(*) from turns").fetchone()[0], 2)
            db.execute("update turns set sha256='bad'")
            with self.assertRaisesRegex(ValueError, "checksum"):
                tr.search(db, self.projects, "orchard", "one")
        self.logs.write_text(self.logs.read_text().replace("winter", "summertime"))
        self.assertEqual(self.scan()["updated_turns"], 1)
        with tr.connect(self.path) as db:
            self.assertFalse(tr.search(db, self.projects, "winter", "one")["hits"])

    def test_bounds(self):
        self.scan()
        with tr.connect(self.path) as db:
            page = tr.search(db, self.projects, "orchard", "one")["hits"][0]["page_id"]

            def read(**args):
                return tr.page_read(db, self.projects, "one", page, **args)

            self.assertEqual(read(lines="2-4", grep="spaces")["text"], "  two spaces\n")
            self.assertEqual(read(lines="3")["text"], "[REDACTED]\n")
            self.assertEqual(read(max_chars=3)["next_offset"], 3)
            self.assertEqual(read(offset=3, max_chars=4)["text"], TEXT[3:7])
            self.assertFalse(tr.search(db, self.projects, "synthetic", "one")["hits"])
            self.assertTrue(
                tr.search(db, self.projects, "synthetic", "one", raw=True)["hits"]
            )
            for args in [{"offset": -1}, {"max_chars": 8193}, {"lines": "2-1"}]:
                with self.assertRaises(ValueError):
                    read(**args)

    def test_masks(self):
        for s in [
            "AKIA" + "Q" * 16,
            "api_key: fictitious-key",
            "AWS_SECRET_ACCESS_KEY=test-only",
            "sk-proj-fictitious",
            "Bearer abc123",
            "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----",
            "export SPECIAL_TEST_NAME=abc",
            '{"authorization": "test"}',
        ]:
            self.assertEqual(tr.redact(s).strip(' {}"export'), "[REDACTED]")

    def test_drive_rejects_private_or_mixed_database(self):
        self.scan()
        with self.assertRaises((ValueError, sqlite3.Error)):
            Findings.load(self.path, "acme")
        row = {
            "format": "reviewed-v1",
            "audience": "acme",
            "subject": "widget",
            "field": "status",
            "value": "Reviewed",
            "observed": 123,
        }
        data = archive_bytes([row], "acme")
        self.assertEqual(Findings.from_bytes(data, "acme").rows, [row])
        shared = self.user / "reviewed.cart"
        shared.write_bytes(data)
        db = sqlite3.connect(shared)
        self.assertEqual(
            db.execute("select name from sqlite_master").fetchall(), [("event_pages",)]
        )
        db.execute("CREATE TABLE turns(raw TEXT)")
        db.close()
        with self.assertRaises(ValueError):
            Findings.load(shared, "acme")

    @skipUnless(find_spec("mcp"), "requires mcp")
    def test_stdio_default_and_opt_out(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        with self.logs.open("a") as log:
            for block in [
                {"type": "tool_use", "name": "check", "id": "one", "input": {}},
                {"type": "tool_use", "name": "check", "id": "two", "input": {}},
                {
                    "type": "tool_result",
                    "tool_use_id": "two",
                    "content": "wrong result",
                },
                {
                    "type": "tool_result",
                    "tool_use_id": "one",
                    "content": "right result\nBearer fake-credential",
                },
            ]:
                log.write(
                    json.dumps(self.row | {"message": {"content": [block]}}) + "\n"
                )

            for date, word in [("2026-01-02", "train"), ("2026-01-03", "bus")]:
                log.write(
                    json.dumps(
                        self.row
                        | {
                            "timestamp": date + "T00:00:00Z",
                            "type": "user",
                            "message": {"role": "user", "content": "weekend " + word},
                        }
                    )
                    + "\n"
                )

        async def ask():
            params = StdioServerParameters(
                command=str(self.user / ".local/share/tape-local/run"),
                args=["serve", "codex"],
                env={"HOME": str(self.user)},
            )
            async with (
                stdio_client(params) as streams,
                ClientSession(*streams) as session,
            ):
                await session.initialize()
                results = await session.call_tool(
                    "personal_search", {"scope": "example", "query": "orchard"}
                )
                hit = results.structuredContent["hits"][0]
                request = {
                    "scope": "example",
                    "agent": "claude",
                    "role": "user",
                    "order": "latest",
                    "limit": 1,
                }
                current = await session.call_tool("personal_search", request)
                self.assertEqual(
                    current.structuredContent["hits"][0]["excerpt"], "weekend bus"
                )
                prior = await session.call_tool(
                    "personal_search",
                    request | {"query": "weekend", "as_of": "2026-01-02"},
                )
                previous = prior.structuredContent["hits"][0]
                self.assertEqual(previous["excerpt"], "weekend train")
                historic = await session.call_tool(
                    "page_read",
                    {
                        "scope": "example",
                        "page_id": previous["page_id"],
                        "navigate": True,
                        "as_of": "2026-01-02",
                    },
                )
                self.assertIsNone(historic.structuredContent["next_user_page_id"])

                async def read(page):
                    reply = await session.call_tool(
                        "page_read",
                        {"scope": "example", "page_id": page, "navigate": True},
                    )
                    return reply.structuredContent

                text = await read(hit["page_id"])
                call = await read(text["next_page_id"])
                result = await read(call["tool_links"][0]["page_id"])
                self.assertEqual(result["turn_index"], 4)
                self.assertEqual(
                    result["text"],
                    "right result\n"
                    + ("Bearer fake-credential" if raw else "[REDACTED]"),
                )
                found = await session.call_tool(
                    "personal_seek",
                    {
                        "scope": "example",
                        "query": "right result",
                        "neighbor_role": "user",
                        "after": 2,
                    },
                )
                window = found.structuredContent
                self.assertEqual(window["anchor"]["excerpt"], result["text"])
                self.assertEqual(window["after"]["excerpt"], "weekend bus")
                self.assertIsNone(window["before"])
                return hit["excerpt"], text["text"]

        for raw in [False, True, False]:
            subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-c",
                    "from tape.ci import main; main()",
                    "init",
                    "--yes",
                    "--full-history",
                    "--client",
                    "codex",
                    *(["--no-redact"] if raw else []),
                ],
                cwd=self.a,
                env={"HOME": str(self.user), "PATH": os.environ["PATH"]},
                check=True,
                capture_output=True,
            )
            expected = TEXT if raw else tr.redact(TEXT)
            self.assertEqual(asyncio.run(ask()), (expected, expected))

    def test_copied_session_and_unregistered(self):
        self.scan()
        copy = self.logs.parent / "second.jsonl"
        copy.write_bytes(self.logs.read_bytes())
        self.assertEqual(self.scan()["updated_turns"], 0)
        copy.write_text(
            json.dumps(
                self.row
                | {"cwd": "/outside", "message": {"content": "orchard migrated"}}
            )
            + "\n"
        )
        self.assertEqual(
            tr.scan(self.user, self.projects, all_history=True)["updated_turns"], 1
        )
        self.assertEqual(
            tr.scan(self.user, self.projects, all_history=True)["updated_turns"], 0
        )
        with tr.connect(self.path) as db:
            self.assertEqual(
                len(
                    tr.search(db, self.projects, "orchard", cross_project=True)["hits"]
                ),
                1,
            )
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone()[0], 2)

    def test_hermes_binary_metadata_and_escaped_secret(self):
        path = self.user / tr.DB_ROOTS["hermes"]
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)
        db.executescript(
            "CREATE TABLE sessions(id,cwd);CREATE TABLE messages(id,session_id,timestamp,role,content,display_identity BLOB);"
        )
        db.execute("INSERT INTO sessions VALUES('h',?)", (self.a,))
        db.execute(
            "INSERT INTO messages VALUES(1,'h',5,'user','ocean',?)", (b"\xff\x00",)
        )
        db.commit()
        db.close()
        self.assertEqual(self.scan()["errors"], 0)
        with tr.connect(self.path) as db:
            record = tr.checked(
                db.execute("SELECT * FROM turns WHERE agent='hermes'").fetchone()
            )
            self.assertEqual(
                record["original"]["display_identity"], {"$bytes_base64": "/wA="}
            )
        nested = json.dumps(
            {"arguments": json.dumps({"api_key": "fictional-private-value"})}
        )
        self.assertNotIn("fictional-private-value", tr.redact(nested))

    def test_capture_and_backup_cli(self):
        env = {"HOME": str(self.user), "PATH": os.environ["PATH"]}
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "tape.session_reports",
                "--agent",
                "claude",
                "--project",
                self.a,
                "--logs",
                str(self.logs.parent),
                "--scope",
                "example",
            ],
            env=env,
            capture_output=True,
            check=True,
        )
        dst = self.user / "private.cart"
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "from tape.ci import main;main()",
                "export-backup",
                str(dst),
            ],
            env=env,
            capture_output=True,
            check=True,
        )
        with tr.connect(dst) as db:
            self.assertEqual(
                tr.checked(db.execute("select * from turns").fetchone())["text"], TEXT
            )

    def test_interleaved_calls_export_and_migration(self):
        def record(kind, **fields):
            return (
                json.dumps(self.row | {"type": kind, "message": {"content": [fields]}})
                + "\n"
            )

        with self.logs.open("a") as log:
            for name in ("a", "b"):
                log.write(
                    record("assistant", type="tool_use", name="run", id=name, input={})
                )
            for name in ("b", "a"):
                log.write(
                    record(
                        "user",
                        type="tool_result",
                        tool_use_id=name,
                        content=name + "\nBearer fake-123",
                    )
                )
        self.scan()
        with tr.connect(self.path, write=True) as db:
            pages = [
                v[0] for v in db.execute("select sha256 from turns order by turn_index")
            ]
            db.execute("drop table tool_links")
        self.assertEqual(self.scan()["updated_turns"], 0)
        copy = self.user / "offline.cart"
        tr.backup(self.user, copy)
        self.logs.unlink()
        with tr.connect(copy) as db:

            def read(n):
                return tr.page_read(db, self.projects, "one", pages[n], navigate=True)

            self.assertIsNone(read(0)["previous_page_id"])
            self.assertEqual(read(1)["next_page_id"], pages[2])
            self.assertEqual(read(1)["tool_links"][0]["page_id"], pages[4])
            self.assertEqual(read(3)["tool_links"][0]["page_id"], pages[2])
            self.assertEqual(read(4)["text"], "a\n[REDACTED]")
            self.assertIsNone(read(4)["next_page_id"])

    def test_ambiguous_or_unrelated_results(self):
        def item(folder, sid, idx, kind):
            payload = {"type": kind, "call_id": "reused"}
            return tr.turn(
                folder,
                "codex",
                sid,
                idx,
                STAMP,
                kind,
                "sample",
                json.dumps({"payload": payload}),
            )

        with tr.connect(self.path, write=True) as db:
            tr.append(
                db,
                [
                    item(self.a, "a", 0, "function_call"),
                    item("/second", "a", 1, "function_call_output"),
                    item(self.a, "b", 1, "function_call_output"),
                ],
            )
            key = db.execute("select sha256 from turns where turn_index=0").fetchone()[
                0
            ]

            def read():
                return tr.page_read(db, self.projects, "one", key, navigate=True)

            self.assertIsNone(read()["next_page_id"])
            self.assertFalse(read()["tool_links"])
            tr.append(db, [item(self.a, "a", 4, "function_call_output")])
            self.assertEqual(read()["tool_links"][0]["turn_index"], 4)
            tr.append(db, [item(self.a, "a", 8, "function_call_output")])
            self.assertFalse(read()["tool_links"])

    def test_hermes_parallel_positions(self):
        with tr.connect(self.path, write=True) as db:
            tr.append(
                db,
                [
                    tr.turn(
                        self.a,
                        "hermes",
                        "s",
                        0,
                        1,
                        "assistant",
                        "run",
                        {"tool_calls": json.dumps([{"id": "a"}, {"id": "b"}])},
                    ),
                    tr.turn(
                        self.a,
                        "hermes",
                        "s",
                        1,
                        2,
                        "tool",
                        "done",
                        {"tool_call_id": "b"},
                    ),
                ],
            )
            result = db.execute(
                "select sha256 from turns where turn_index=1"
            ).fetchone()[0]
            out = tr.page_read(db, self.projects, "one", result, navigate=True)
            self.assertEqual(out["tool_links"][0]["target_position"], 1)

    def test_cross_agent_decision_as_of(self):
        # Append in reverse source order. The user changed their preference
        # on another client. Later assistant prose isn't a user decision.
        def note(agent, role, stamp, choice):
            return tr.turn(
                self.a,
                agent,
                agent,
                1,
                stamp,
                role,
                "weekend " + choice,
                {} if agent == "hermes" else "{}",
            )

        with tr.connect(self.path, write=True) as db:
            tr.append(
                db,
                [
                    note("opencode", "user", None, "undated"),
                    note("antigravity", "user", "2026-01-12T11:11:11", "naive"),
                    note("hermes", "assistant", 1767398400, "flights"),
                    note("codex", "user", "2026-01-01T19:00:00-05:00", "buses"),
                    note("claude", "user", "2026-01-01T23:59:59.999999Z", "trains"),
                ],
            )

            def history(**opts):
                return tr.search(db, self.projects, scope="one", order="latest", **opts)

            self.assertEqual(
                history(role="user", limit=1)["hits"][0]["excerpt"], "weekend buses"
            )
            earlier = history(query="weekend", role="user", as_of="2026-01-01")
            self.assertEqual(
                [v["excerpt"] for v in earlier["hits"]], ["weekend trains"]
            )
            moment = "2026-01-02T00:00:00Z"
            self.assertEqual(
                history(since=moment, as_of=moment)["hits"][0]["agent"], "codex"
            )
            self.assertEqual(
                history(agent="hermes")["hits"][0]["excerpt"], "weekend flights"
            )
            self.assertEqual(len(history()["hits"]), 3)
            self.assertEqual(
                len(tr.search(db, self.projects, "weekend", "one")["hits"]), 5
            )
            self.assertEqual(len(history(query="weekend", agent="opencode")["hits"]), 0)
            with self.assertRaises(ValueError):
                history(since="2026-01-04", as_of="2026-01-02")
            with self.assertRaises(ValueError):
                history(as_of="2026-01-01T00:00")
            with self.assertRaises(ValueError):
                history(cross_project=True)
            with self.assertRaises(ValueError):
                tr.search(db, self.projects, "weekend", "one", order="other")
            with self.assertRaises(ValueError):
                tr.page_read(
                    db,
                    self.projects,
                    "one",
                    history()["hits"][0]["page_id"],
                    as_of="2026-01-01",
                )

    def test_tied_observations_and_replacement(self):
        with tr.connect(self.path, write=True) as db:

            def note(i, ts=STAMP):
                return tr.turn(
                    self.a, "claude", "s", i, ts, "user", "travel by bus", "{}"
                )

            tr.append(db, [note(i) for i in range(4)])

            def query(**kw):
                return tr.search(
                    db, self.projects, "travel", "one", order="earliest", **kw
                )

            first = query(limit=2)
            second = query(offset=first["next_offset"], limit=2)
            self.assertIsNone(second["next_offset"])
            self.assertEqual(first["hits"] + second["hits"], query()["hits"])
            tr.append(db, [note(1, "2026-02-01T00:00:00Z")])
            self.assertEqual(len(query(as_of="2026-01-01")["hits"]), 3)
            self.assertEqual(
                db.execute("select count(*) from turn_times").fetchone()[0], 4
            )
            db.execute("drop table turn_times")
            db.commit()
        with tr.connect(self.path, write=True) as db:
            self.assertEqual(len(query(as_of="2026-01-01")["hits"]), 3)

    def test_no_future_links(self):
        def make(i, kind, ts):
            p = {"type": kind, "call_id": "x"}
            return tr.turn(
                self.a, "codex", "s", i, ts, kind, "wood", json.dumps({"payload": p})
            )

        with tr.connect(self.path, write=True) as db:
            tr.append(
                db,
                [
                    make(0, "user", STAMP),
                    make(1, "function_call", STAMP),
                    make(2, "function_call_output", "2026-01-02T00:00:00Z"),
                    make(3, "user", None),
                    make(4, "user", "2026-01-03T01:00:00Z"),
                ],
            )
            ids = [
                r[0] for r in db.execute("select sha256 from turns order by turn_index")
            ]

            def read(as_of):
                return tr.page_read(
                    db, self.projects, "one", ids[1], navigate=True, as_of=as_of
                )

            self.assertIsNone(read(STAMP)["next_page_id"])
            self.assertIsNone(read(STAMP)["next_user_page_id"])
            self.assertEqual(read(STAMP)["previous_user_page_id"], ids[0])
            self.assertFalse(read(STAMP)["tool_links"])
            self.assertEqual(read("2026-01-02")["tool_links"][0]["page_id"], ids[2])
            self.assertIsNone(read("2026-01-02")["next_user_page_id"])
            self.assertEqual(read("2026-01-03")["next_user_page_id"], ids[4])
            self.assertEqual(read("")["next_user_page_id"], ids[3])
            with self.assertRaises(ValueError):
                tr.page_read(db, self.projects, "one", ids[3], as_of="2026-01-04")
