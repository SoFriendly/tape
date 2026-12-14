"""Protect live conversation boundaries without changing private archives."""

import json
import sqlite3
import time
import unittest
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tape import drive_activity, transcripts
from tape.drive_dialogue import dialogue
from tape.drive_stream import Node


@contextmanager
def participant():
    with (
        TemporaryDirectory() as tmp,
        patch.object(Path, "home", return_value=Path(tmp).resolve()),
    ):
        root = Path.home()
        project = root / "checkout"
        project.mkdir()
        home = root / ".local/share/tape-local"
        home.mkdir(parents=True)
        (home / "projects.json").write_text(json.dumps({"demo": str(project)}))
        (home / "personal.json").write_text("{}")
        yield Node(home)


SYNTHETIC_ACCESS_ID = "AKIA" + "X" * 16

EXPECTED = {
    "codex": ["user", "tool_call", "tool_result"],
    "claude": ["assistant"],
    "antigravity-app": ["user"],
    "opencode": ["assistant"],
    "hermes": ["assistant"],
}


def write_sessions(node):
    user = Path.home()
    root = node.binding("demo")
    assert Path(root).parent == user and Path(root).name == "checkout"
    stamp = datetime.now(UTC).isoformat()

    def log(provider, name, rows):
        path = user / transcripts.JSON_ROOTS[provider] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x") as out:
            for row in rows:
                print(
                    json.dumps({"timestamp": stamp, "native": "hiddenNative", **row}),
                    file=out,
                )

    def item(payload, **extra):
        return dict(type="response_item", payload=payload, **extra)

    log(
        "codex",
        "hiddenSession.jsonl",
        [
            {"type": "session_meta", "payload": {"cwd": root, "id": "hiddenSession"}},
            item(
                {"role": "user", "content": "hiddenOld"},
                timestamp="2020-01-01T00:00:00Z",
            ),
            item({"role": "system", "content": "hiddenSystem"}),
            item(
                {
                    "role": "user",
                    "content": f"Probe codex {root}\nAPI_KEY=hiddenAssignment",
                }
            ),
            item(
                {
                    "type": "function_call",
                    "name": "inspect",
                    "arguments": json.dumps({"token": "hiddenToken"}),
                    "call_id": "hiddenCallId",
                    "provider_metadata": "hiddenPayload",
                }
            ),
            item(
                {
                    "type": "function_call_output",
                    "output": "Probe result Bearer hiddenBearer",
                    "call_id": "hiddenCallId",
                    "provider_metadata": "hiddenPayload",
                }
            ),
            {"type": "turn_context", "payload": {"cwd": root + "/nested"}},
            item({"role": "assistant", "content": "hiddenNested"}),
            {
                "type": "turn_context",
                "payload": {"cwd": str(user / "sibling" / "checkout")},
            },
            item({"role": "user", "content": "hiddenSibling"}),
        ],
    )
    log(
        "claude",
        "hiddenSession.jsonl",
        [
            {
                "type": "assistant",
                "cwd": root,
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "hiddenReasoning"},
                        {
                            "type": "tool_use",
                            "name": "read",
                            "input": {"path": "fixture.py"},
                            "id": "hiddenToolId",
                            "metadata": "hiddenToolMeta",
                        },
                        {"type": "text", "text": "Probe claude sk-proj-hiddenApiKey"},
                    ],
                },
            }
        ],
    )
    log(
        "antigravity-app",
        "hiddenSession/.system_generated/logs/transcript.jsonl",
        [
            {
                "type": "USER_INPUT",
                "source": "USER_EXPLICIT",
                "cwd": root,
                "content": f"Probe antigravity-app {SYNTHETIC_ACCESS_ID}",
            },
            {"type": "SYSTEM_METADATA", "content": "hiddenInternal", "cwd": root},
            {
                "type": "USER_INPUT",
                "source": "USER_EXPLICIT",
                "cwd": root,
                "truncated_fields": ["content"],
                "content": "<USER_REQUEST>\nprivate\n</USER_REQUEST>\n<ADDITIONAL_METADATA>hiddenTruncated",
            },
        ],
    )
    for agent in ("opencode", "hermes"):
        path = user / transcripts.DB_ROOTS[agent]
        path.parent.mkdir(parents=True, exist_ok=True)
        assert not path.exists()
        with closing(sqlite3.connect(path)) as db, db:
            if agent == "opencode":
                db.executescript(
                    "CREATE TABLE session(id,directory);CREATE TABLE message(id,session_id,time_created,data);CREATE TABLE part(id,session_id,message_id,data);"
                )
                db.execute("INSERT INTO session VALUES('hiddenSession',?)", (root,))
                db.execute(
                    "INSERT INTO message VALUES('m','hiddenSession',?,?)",
                    (int(time.time() * 1000), json.dumps({"role": "assistant"})),
                )
                db.execute(
                    "INSERT INTO part VALUES('p','hiddenSession','m',?)",
                    (
                        json.dumps(
                            {
                                "type": "text",
                                "text": "Probe opencode\n-----BEGIN PRIVATE KEY-----\nhiddenKey\n-----END PRIVATE KEY-----",
                            }
                        ),
                    ),
                )
            else:
                db.executescript(
                    "CREATE TABLE sessions(id,cwd);CREATE TABLE messages(id,session_id,timestamp,role,content);"
                )
                db.execute("INSERT INTO sessions VALUES('hiddenSession',?)", (root,))
                db.execute(
                    "INSERT INTO messages VALUES(1,'hiddenSession',?,'assistant',?)",
                    (time.time(), "Probe hermes\nCUSTOM_ENV=hiddenEnv"),
                )
    return {"ready": True}


def check_turns(events):
    assert len(events) == sum(map(len, EXPECTED.values())), len(events)
    raw = json.dumps(events)
    for marker in ("hidden", SYNTHETIC_ACCESS_ID, "/checkout", "/var/folders/"):
        assert marker not in raw, marker
    for agent, roles in EXPECTED.items():
        rows = [e for e in events if e["agent"] == agent]
        assert [e["conditions"]["role"] for e in rows] == roles
        assert all(e["kind"] == "turn" and "[REDACTED]" in e["text"] for e in rows)
        assert any("Probe " + agent in e["text"] for e in rows)
    assert "[project]" in raw and "Probe result" in raw and "inspect" in raw


class ConversationPrivacy(unittest.TestCase):
    def test_multi_provider_boundary(self):
        with participant() as node:
            user = Path.home()
            (node.home / "setup.json").write_text('{"full_history":true}')
            stream = node.create("demo", "disposable", "conversation", consent=True)
            write_sessions(node)
            result = transcripts.scan(user, {}, all_history=True)
            self.assertEqual(result, {"updated_turns": 13, "errors": 0})
            self.assertEqual(drive_activity.collect(node, stream), 7)
            self.assertEqual(drive_activity.collect(node, stream), 0)
            events = [row["event"] for row in node.activity(stream)]
            check_turns(events)
            self.assertIn("fixture.py", str(events))
            with transcripts.connect(transcripts.archive_path(user)) as db:
                originals = str(
                    [
                        transcripts.checked(row)["original"]
                        for row in db.execute("SELECT * FROM turns")
                    ]
                )
                for marker in (
                    "hiddenSystem",
                    "hiddenToolId",
                    "hiddenPayload",
                    "hiddenTruncated",
                    "hiddenInternal",
                    "hiddenReasoning",
                    "hiddenKey",
                    "hiddenSession",
                ):
                    self.assertIn(marker, originals)
            for mode in ("automatic", "curated"):
                other = node.create("demo", mode, mode, consent=True)
                with patch.object(drive_activity, "_turns", side_effect=AssertionError):
                    self.assertEqual(drive_activity.collect(node, other), 0)

    def test_nested_results_and_calls(self):
        call = {
            "name": "inspect",
            "arguments": {"path": "test.py"},
            "metadata": "hidden",
        }
        tests = {
            "hermes": {
                "content": "checking",
                "tool_calls": json.dumps([{"id": "hidden", "function": call}]),
            },
            "antigravity": {
                "type": "PLANNER_RESPONSE",
                "content": "checking",
                "tool_calls": [call],
            },
            "opencode": {
                "message": {"data": '{"role":"assistant"}'},
                "parts": [
                    {
                        "data": json.dumps(
                            {
                                "type": "tool",
                                "tool": "inspect",
                                "state": {
                                    "input": {"path": "test.py"},
                                    "output": "checking",
                                    "metadata": "hidden",
                                },
                            }
                        )
                    }
                ],
            },
            "claude": {
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "content": [
                                {"type": "text", "text": "checking test.py inspect"},
                                {"type": "thinking", "thinking": "hidden"},
                            ],
                        }
                    ]
                }
            },
            "codex": {
                "payload": {
                    "type": "function_call",
                    "name": "inspect",
                    "arguments": "checking test.py",
                    "call_id": "hidden",
                    "metadata": "hidden",
                }
            },
        }
        for agent, raw in tests.items():
            with self.subTest(agent=agent):
                text = dialogue({"agent": agent, "original": raw})
                self.assertIn("test.py", text)
                self.assertIn("checking", text)
                self.assertIn("inspect", text)
                self.assertNotIn("hidden", text)
        self.assertEqual(
            dialogue({"agent": "unknown", "original": {"text": "hidden"}}), ""
        )
