import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from tape import attempt_hook as hook
from tape import auto_attempts as aa
from tape import drive_review as drive
from tape.review import Findings
from tape.studio import ingest


class Private(TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = self.user / ".local/share/tape-local"
        self.home.mkdir(parents=True)
        self.root = str(self.user / "project")
        Path(self.root).mkdir()
        self.projects = {"demo": self.root}
        (self.home / "projects.json").write_text(json.dumps(self.projects))
        (self.home / "personal.json").write_text("{}")
        self.file = "src/display_refresh.py"
        self.t = aa.Trace("claude", "a" * 64, self.root, "1" * 40)
        self.t.ts = 10
        self.t.prompt("board=x4pro controller=ssd1683")
        self.t.edit(self.file, "cache=false", "cache=true")
        self.t.turn = 4
        self.t.tool(
            "Bash",
            {"command": "pytest"},
            "private\n1 failed, 2 passed in 0.1s\nBearer secret",
            False,
        )
        self.event = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Edit",
            "tool_input": {"file_path": self.file},
            "session_id": "run",
        }

    def test_capture(self):
        path = self.user / ".claude/projects/example.jsonl"
        path.parent.mkdir(parents=True)

        def rec(kind, content):
            return {
                "type": kind,
                "cwd": self.root,
                "timestamp": "2026-01-01T00:00:00Z",
                "message": {"content": content},
            }

        def pair(i, name, args, content="", error=False):
            return [
                rec(
                    "assistant",
                    [{"type": "tool_use", "id": i, "name": name, "input": args}],
                ),
                rec(
                    "user",
                    [
                        {
                            "type": "tool_result",
                            "tool_use_id": i,
                            "content": content,
                            "is_error": error,
                        }
                    ],
                ),
            ]

        rows = (
            [rec("user", "board=x4pro")]
            + pair(
                "a",
                "Edit",
                {
                    "file_path": self.file,
                    "old_string": "private",
                    "new_string": "hidden",
                },
            )
            + pair("b", "Bash", {"command": "pytest"}, "Exit code 1\nprivate", True)
            + [rec("user", "didn't work, revert that. password=private")]
            + pair("c", "Bash", {"command": "git checkout -- " + self.file})
        )
        path.write_text("".join(json.dumps(v) + "\n" for v in rows))
        for _ in range(2):
            self.assertEqual(ingest(self.home, self.projects, self.user)["errors"], 0)
        cards = aa.read(self.user, self.root)
        self.assertEqual(
            {v["outcome"] for v in cards}, {"reverted", "failed_check", "rejected"}
        )
        self.assertEqual(len(cards), 3)
        self.assertNotIn("private", json.dumps(cards))
        self.assertNotIn("hidden", json.dumps(cards))
        self.assertTrue(all(v["conditions"] == {"board": "x4pro"} for v in cards))
        self.assertNotIn("personal_auto", (self.home / "cursor.json").read_text())

    def test_other_adapters(self):
        stamp = "2026-01-01T01:00:00Z"
        file = self.user / "sample.jsonl"

        def check(agent, rows):
            file.write_text(
                "".join(json.dumps({"timestamp": stamp, **r}) + "\n" for r in rows)
            )
            t = aa.traces(file, agent, self.projects.values())[0]
            self.assertEqual(t.cards[0]["outcome"], "reverted")

        calls = [
            {
                "type": "custom_tool_call",
                "call_id": "1",
                "name": "apply_patch",
                "input": "*** Update File: " + self.file,
            },
            {
                "type": "custom_tool_call_output",
                "call_id": "1",
                "output": "Success. Updated the following files:",
            },
            {
                "type": "function_call",
                "name": "exec_command",
                "call_id": "2",
                "arguments": json.dumps({"cmd": "git restore " + self.file}),
            },
            {
                "type": "function_call_output",
                "call_id": "2",
                "output": "Process exited with code 0",
            },
        ]
        check(
            "codex",
            [
                {
                    "type": "session_meta",
                    "payload": {"cwd": self.root, "git": {"commit_hash": "a" * 40}},
                }
            ]
            + [{"type": "response_item", "payload": v} for v in calls],
        )
        rows = []
        for name, args in [
            ("write_to_file", {"TargetFile": str(Path(self.root) / self.file)}),
            (
                "run_command",
                {"Cwd": self.root, "CommandLine": "git restore " + self.file},
            ),
        ]:
            for r in [
                {
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": name, "args": args}],
                },
                {"type": name.upper()},
            ]:
                rows.append(
                    dict(r, source="MODEL", status="DONE", step_index=len(rows))
                )
        check("antigravity", rows)
        db = sqlite3.connect(":memory:")
        db.executescript(
            "CREATE TABLE session(id,directory,parent_id);CREATE TABLE part(id,session_id,time_updated,data);"
        )
        db.execute("INSERT INTO session VALUES('a',?,null)", (self.root,))
        for i, (name, args) in enumerate(
            [
                ("edit", {"filePath": self.file}),
                ("bash", {"command": "git reset --hard"}),
            ]
        ):
            db.execute(
                "INSERT INTO part VALUES(?,'a',?,?)",
                (
                    i,
                    i + 1000,
                    json.dumps(
                        {"tool": name, "state": {"status": "completed", "input": args}}
                    ),
                ),
            )
        self.assertEqual(
            aa.open_traces(db, self.root)[0].cards[0]["outcome"], "reverted"
        )
        db.close()

    def test_quiet(self):
        aa.save(self.user, self.t)

        def warn(event):
            return hook.warning(self.user, self.root, event, dedupe=True)

        self.assertIn("Enabled cache", warn(self.event))
        self.assertEqual(warn(self.event), "")
        self.assertEqual(warn(self.event | {"tool_name": "Read"}), "")
        for text in (
            "what about display refresh?",
            "change a document referencing display refresh",
            "fix main.py",
            "",
        ):
            self.assertEqual(
                warn({"hook_event_name": "UserPromptSubmit", "prompt": text}), ""
            )
        self.assertIn(
            "Failed check",
            warn(
                {"hook_event_name": "UserPromptSubmit", "prompt": "try display refresh"}
            ),
        )
        with patch.object(
            hook.subprocess, "run", return_value=Mock(stdout=b"file")
        ) as run:
            note = hook.check(self.root, self.t.cards[0], {"board": "x4"})
            self.assertIn("files changed", note)
            self.assertIn("board changed", note)
            self.assertIn("1" * 40 + "..HEAD", run.call_args.args[0])
        with patch.object(hook.subprocess, "run", return_value=Mock(stdout=b"")):
            self.assertIn(
                "tags match", hook.check(self.root, self.t.cards[0], self.t.tags)
            )
        for name in [
            "../foo",
            ".env",
            "secrets.json",
            "test/credentials.py",
            "/outside/path",
            "src/sk-example.py",
        ]:
            self.assertIsNone(aa.filename(self.root, name))

    def test_inverse_and_reset(self):
        for git in [
            "git restore --staged " + self.file,
            "git reset HEAD -- " + self.file,
            "git checkout -- unrelated",
        ]:
            self.t.tool("Bash", {"command": git}, "", True)
        self.assertEqual(len(self.t.cards), 1)
        self.t.edit(self.file, "cache=true", "cache=false")
        self.assertEqual(self.t.cards[-1]["evidence"]["quote"], "inverse edit")

    def test_deck(self):
        aa.save(self.user, self.t)
        with patch.object(Path, "home", return_value=self.user):
            draft = drive.drafts(self.home, "demo")[0]
            draft.pop("private")
            preview = drive.approve_draft(self.home, scope="demo", **draft)
            blob = drive.approve_draft(
                self.home, scope="demo", **draft, approval=preview["approval"]
            )
            rows = Findings.from_bytes(blob, "demo").rows
            self.assertEqual(rows, [preview["finding"]])
            self.assertNotIn("session", json.dumps(rows))
            self.assertNotIn("passed", json.dumps(rows))
            with self.assertRaises(ValueError):
                drive.approve_draft(
                    self.home,
                    scope="demo",
                    **(draft | {"subject": "other"}),
                    approval=preview["approval"],
                )

    def test_install(self):
        base = json.dumps(
            {"hooks": {"Stop": [{"hooks": []}]}, "theme": "dark"}
        ).encode()
        after = hook.configure(base, self.home / "run", False)
        self.assertEqual(hook.configure(after, self.home / "run", False), after)
        self.assertEqual(
            json.loads(hook.configure(after, self.home / "run", True)), json.loads(base)
        )

    def test_timeout_handoff(self):
        import contextlib
        from datetime import datetime
        from io import BytesIO, StringIO

        path = self.user / ".claude/projects/history.jsonl"
        path.parent.mkdir(parents=True)

        def row(role, content):
            return {
                "type": role,
                "timestamp": "2026-12-08T12:00:00-05:00",
                "cwd": self.root,
                "message": {"role": role, "content": content},
            }

        def edit(key, old, new):
            return [
                row(
                    "assistant",
                    [
                        {
                            "type": "tool_use",
                            "name": "Edit",
                            "id": key,
                            "input": {
                                "file_path": "client.py",
                                "old_string": old,
                                "new_string": new,
                            },
                        }
                    ],
                ),
                row(
                    "user",
                    [{"type": "tool_result", "tool_use_id": key, "content": "ok"}],
                ),
            ]

        lines = [
            row("user", "Try eight seconds"),
            *edit("first", "timeout = 4", "timeout = 8"),
            row("user", "Retries doubled, revert that."),
            *edit("reverse", "timeout = 8", "timeout = 4"),
        ]
        path.write_text("".join(json.dumps(r) + "\n" for r in lines))
        self.assertEqual(ingest(self.home, self.projects, self.user)["errors"], 0)
        event = {
            "cwd": self.root,
            "session_id": "fresh-codex",
            "hook_event_name": "PreToolUse",
            "tool_name": "apply_patch",
        }

        def send(value):
            data = json.dumps(
                event
                | {
                    "tool_input": {
                        "input": f"*** Begin Patch\n*** Update File: client.py\n@@\n-timeout = 4\n+timeout = {value}\n*** End Patch"
                    }
                }
            ).encode()
            buf = StringIO()
            with (
                patch.object(Path, "home", return_value=self.user),
                patch.object(hook.time, "time",return_value=1800000000),
                patch.object(hook.sys, "stdin", buffer=BytesIO(data)),
                contextlib.redirect_stdout(buf),
            ):
                hook.main(self.home)
            return buf.getvalue()

        self.assertEqual(send(6), "")
        note = json.loads(send(8))["hookSpecificOutput"]["additionalContext"]
        self.assertIn(
            datetime.fromisoformat(lines[0]["timestamp"])
            .astimezone()
            .strftime("%A %Y-%m-%d"),
            note,
        )
        self.assertIn("Claude Code", note)
        self.assertIn("timeout 4 → 8", note)
        self.assertIn("User reported “Retries doubled” (turn 3)", note)
        self.assertIn(":5.", note)
        self.assertEqual(send(8), "")

    def test_partial_inverse_replay(self):
        t = self.t
        t.prompt("new work")
        t.edit("radio.c", "a", "a\nconfigure_filter();")
        t.turn = 6
        t.prompt("other work")
        t.edit("radio.c", "b\nconfigure_filter();", "b")
        event = self.event | {
            "tool_input": {
                "file_path": "radio.c",
                "old_string": "c",
                "new_string": "c\nconfigure_filter();",
            }
        }
        self.assertEqual(
            hook.match(self.root, event, t.cards, 100)[0]["evidence"]["turn"], 6
        )
        self.assertNotIn("configure_filter", json.dumps(t.cards))
        sibling = str(self.user / "other")
        self.assertEqual(
            aa.edit_root(self.root, sibling + "/radio.c", {self.root}), self.root
        )
        self.assertEqual(
            aa.edit_root(self.root, sibling + "/radio.c", {self.root, sibling}), sibling
        )
