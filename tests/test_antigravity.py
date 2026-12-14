import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape.antigravity import ROOTS, TRANSCRIPT
from tape.deck import SessionView, snapshot
from tape.machines import packet
from tape.session_reports import collect
from tape.studio import ingest


class Antigravity(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.user = Path(folder.name).resolve()
        self.project = self.user / "project"
        self.root = self.user / ROOTS["antigravity"]
        self.path = self.root / "test-session" / TRANSCRIPT
        self.path.parent.mkdir(parents=True)
        self.projects = {"example-sdk": str(self.project)}
        (self.user / "projects.json").write_text(json.dumps(self.projects))
        self.call = {
            "name": "run_command",
            "args": {
                "Cwd": json.dumps(str(self.project)),
                "CommandLine": json.dumps("pytest -q --private"),
            },
        }
        self.start = {
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "status": "DONE",
            "step_index": 3,
            "tool_calls": [self.call],
        }
        self.done = {
            "type": "RUN_COMMAND",
            "source": "MODEL",
            "status": "DONE",
            "step_index": 4,
            "created_at": "2026-11-28T10:00:00Z",
            "content": "private\n9 passed in 0.14s",
        }

    def write(self, *rows):
        self.path.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def test_capture_and_deck(self):
        self.write(self.start, self.done)
        self.path.with_name("transcript_full.jsonl").write_bytes(self.path.read_bytes())
        for expected in (1, 0):
            self.assertEqual(
                ingest(self.user, self.projects, self.user)["added"]["example-sdk"],
                expected,
            )
        data = packet(self.user, "Studio")
        (row,) = data["reports"]["example-sdk"]
        self.assertEqual(row["source"]["session"], sha256(b"test-session").hexdigest())
        self.assertEqual(row["source"]["turn"], 1)
        self.assertEqual(row["state"], {"result": "passed", "passed": 9})
        self.assertNotIn("private", json.dumps(data))
        self.assertNotIn(str(self.project), json.dumps(data))
        view = SessionView(
            self.project, "demo", {"antigravity": self.root}, review=True
        )
        (event,) = snapshot([view])["events"]
        self.assertEqual(event["source"], row["source"])

    def test_ambiguous_and_incomplete(self):
        for rows in [
            [self.start, self.done | {"status": "RUNNING"}],
            [self.start, self.done | {"step_index": 7}],
            [self.start, self.done | {"truncated_fields": ["content"]}],
            [self.start | {"tool_calls": [self.call, self.call]}, self.done],
            [self.start, {}, self.done],
            [self.start, self.done | {"source": "USER_EXPLICIT"}],
            [self.start, self.done | {"created_at": "2026-11-28"}],
        ]:
            self.write(*rows)
            self.assertFalse(collect([self.path], "antigravity", self.project))
        self.write(self.start, self.done)
        self.assertFalse(collect([self.path], "antigravity", self.user))
        self.path.write_text(self.path.read_text().rstrip())
        self.assertFalse(collect([self.path], "antigravity", self.project))

    def test_folder_symlink(self):
        self.write(self.start, self.done)
        moved = self.user / "other"
        self.path.parent.rename(moved)
        self.path.parent.symlink_to(moved)
        self.assertFalse(collect([self.path], "antigravity", self.project))

    def test_unassigned(self):
        from tape.private_search import browse

        def message(text, **changes):
            return {
                "type": "USER_INPUT",
                "source": "USER_EXPLICIT",
                "status": "DONE",
                "created_at": "2026-10-10T00:01:00Z",
                "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nprivate metadata\n</ADDITIONAL_METADATA>",
                **changes,
            }

        rows = [
            message("The harbor is green"),
            message("That looks worse."),
            message("password red"),
            message("No", source="MODEL"),
            message("No", truncated_fields=["content"]),
            message("No", created_at="invalid"),
            message("[TAPE automatic evidence] No"),
            message("No</USER_REQUEST>"),
            message("No", status="ERROR"),
            message("No", type="PLANNER_RESPONSE"),
            message("No", content="plain"),
        ]
        self.path.write_text(
            "".join(json.dumps(r) + "\n" for r in rows)
            + json.dumps(message("incomplete"))
        )
        ingest(self.user, self.projects, self.user)
        self.assertFalse(browse(self.user, user=self.user)["rows"])

        def search(**kw):
            return browse(self.user, user=self.user, unassigned=True, **kw)

        hits = search()
        self.assertEqual((hits["projects"], hits["total"]), (0, 2))
        self.assertNotIn("metadata", str(hits))
        self.assertNotIn("review_key", str(hits))
        self.assertNotIn("harbor", str(packet(self.user, "Laptop")))
        self.assertFalse(search(as_of="2026-10-09")["rows"])
        (hit,) = search(query="harbor", cue="regression")["rows"]
        self.assertIsNone(hit["scope"])
        self.assertEqual(hit["source"]["turn"], 1)
        self.assertEqual(hit["prior_user"][0]["quote"], "The harbor is green")
        with self.assertRaises(ValueError):
            search(earlier=True)
        other = self.user / "other"
        self.path.rename(other)
        self.path.symlink_to(other)
        self.assertFalse(search()["rows"])

    def cli(self):
        import sqlite3
        from datetime import datetime
        from unittest.mock import patch

        pin = patch.object(Path, "home", return_value=self.user)
        pin.start()
        self.addCleanup(pin.stop)
        self.project.mkdir()
        self.db = sqlite3.connect(
            self.root.parent / "conversation_summaries.db", isolation_level=None
        )
        self.addCleanup(self.db.close)
        self.db.execute(
            "CREATE TABLE conversation_summaries(conversation_id,workspace_uris,nesting_depth,parent_conversation_id,battle_id)"
        )
        self.db.execute(
            "INSERT INTO conversation_summaries VALUES ('test-session',?,0,'','')",
            (json.dumps([self.project.as_uri()]),),
        )
        self.history = self.root.parent / "history.jsonl"
        question = "The harbor gate is still closed"
        self.msg = {
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "status": "DONE",
            "created_at": "2026-10-10T00:01:00Z",
            "content": f"<USER_REQUEST>\n{question}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nprivate\n</ADDITIONAL_METADATA>",
        }
        self.write(self.msg)
        self.event = {
            "display": question,
            "workspace": str(self.project),
            "timestamp": int(
                datetime.fromisoformat(self.msg["created_at"]).timestamp() * 1000
            ),
        }
        self.history.write_text(json.dumps(self.event) + "\n")
        self.assertEqual(ingest(self.user, self.projects, self.user)["errors"], 0)

    def test_workspace_corroboration(self):
        from tape import approved, local_history, paired_topics, private_search

        self.cli()
        scope = "example-sdk"
        (hit,) = private_search.browse(self.user)["rows"]
        self.assertEqual(hit["scope"], scope)
        self.assertNotIn("harbor", (self.user / "cursor.json").read_text())
        self.assertNotIn("harbor", json.dumps(packet(self.user, "Studio")))
        reopened = local_history.review_message(
            self.user, scope, hit["review_key"], session=hit["source"]["session"]
        )
        self.assertEqual(reopened["rows"][0]["quote"], self.event["display"])
        args = (self.user, scope, "gate status", hit["review_key"])
        card = approved.review(*args)
        self.assertFalse(approved.recall(self.user, scope)["topics"])
        approved.review(*args, approval=card["approval"])
        record = approved.recall(self.user, scope, "gate status")["record"]
        paired_topics._validate("gate status", record)
        self.assertEqual(record["statements"][0]["agent"], "antigravity")
        self.assertFalse(collect([self.path], "antigravity", self.project))
        self.db.execute("UPDATE conversation_summaries SET nesting_depth=1")
        self.assertFalse(private_search.browse(self.user)["rows"])
        self.assertEqual(local_history.browse(self.user, scope)["unavailable"], 1)
        ingest(self.user, self.projects, self.user)
        self.assertFalse(local_history.coverage(self.user))

    def test_ambiguous_workspace(self):
        from tape import private_search

        self.cli()
        for event in [
            self.event | {"workspace": "/old/project"},
            self.event | {"display": "other"},
            self.event | {"timestamp": self.event["timestamp"] + 60000},
            self.event | {"type": "slash_command"},
        ]:
            self.history.write_text(json.dumps(event) + "\n")
            self.assertFalse(private_search.browse(self.user)["rows"])
        self.history.write_text((json.dumps(self.event) + "\n") * 2)
        self.assertFalse(private_search.browse(self.user)["rows"])
        self.history.write_text(json.dumps(self.event) + "\n")
        self.db.execute(
            "UPDATE conversation_summaries SET workspace_uris=?",
            (json.dumps([self.project.as_uri(), "file:///other"]),),
        )
        self.assertFalse(private_search.browse(self.user)["rows"])
        self.assertEqual(private_search.browse(self.user, unassigned=True)["total"], 1)

    def test_moved_session(self):
        from tape import approved, local_history, private_search, session_links

        self.cli()
        new = self.user / "new" / self.project.name
        new.parent.mkdir()
        self.project.rename(new)
        scope = "example-sdk"
        projects = {scope: str(new)}
        (self.user / "projects.json").write_text(json.dumps(projects))

        def capture():
            self.assertEqual(ingest(self.user, projects, self.user)["errors"], 0)

        capture()
        self.assertFalse(private_search.browse(self.user)["rows"])
        (hit,) = private_search.browse(self.user, unassigned=True)["rows"]
        session = hit["source"]["session"]

        def review(*args):
            return session_links.review(self.user, session, *args)

        self.assertEqual(review()["choices"], [{"scope": scope, "folder": str(new)}])
        with self.assertRaises(ValueError):
            review("../wrong")
        card = review(scope)
        self.assertEqual(card["messages"], 1)
        self.assertFalse(local_history.coverage(self.user))
        self.write({}, self.msg)
        with self.assertRaises(ValueError):
            review(scope, card["approval"])
        card = review(scope)
        self.assertTrue(review(scope, card["approval"])["linked"])
        capture()
        (item,) = private_search.browse(self.user)["rows"]
        self.assertEqual(item["scope"], scope)
        self.assertEqual(
            local_history.browse(self.user, scope, dialogue=True)["total"], 1
        )
        self.assertFalse(approved.recall(self.user, scope)["topics"])
        self.assertNotIn("harbor", (self.user / "session-links.json").read_text())
        self.assertNotIn("harbor", str(packet(self.user, "Laptop")))
        self.project.mkdir()
        self.assertFalse(private_search.browse(self.user)["rows"])
        self.project.rmdir()
        self.write(self.msg)
        self.assertFalse(private_search.browse(self.user)["rows"])
        self.write({}, self.msg)
        self.assertTrue(private_search.browse(self.user)["rows"])
        self.assertFalse(review("", review()["approval"])["linked"])
        self.assertFalse(private_search.browse(self.user)["rows"])
        self.assertFalse(local_history.browse(self.user, scope)["rows"])
        capture()
        self.assertFalse(local_history.coverage(self.user))
