import json
import tempfile
import unittest
from pathlib import Path

from cryptography.exceptions import InvalidSignature

from tape.drive_stream import Node, digest
from tape.drive_transport import listen, sync


class Subscriptions(unittest.TestCase):
    def node(self, name):
        root = self.base / name
        root.mkdir()
        project = root / "checkout"
        project.mkdir()
        (root / "projects.json").write_text(json.dumps({"work": str(project)}))
        return Node(root)

    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.host = self.node("a")
        self.peer = self.node("b")
        self.reader = self.node("c")
        self.stream = self.host.create("work", "example", "curated", consent=True)
        self.endpoint = self.enterContext(listen(self.host))
        for device, write in [(self.peer, True), (self.reader, False)]:
            invite = self.host.invite(
                self.stream, device.contact, collaborate=write, consent=True
            )
            device.subscribe(
                "work",
                invite,
                self.endpoint,
                consent=True,
                publisher=self.host.device,
                contribute=write,
            )

    def submit(self, node, i, **extra):
        args = {
            "kind": "finding",
            "source": str(i),
            "text": f"case {i}",
            "agent": "owner",
            "observed": 1234 + i,
        }
        return node.publish(self.stream, **(args | extra))

    def test_sync(self):
        first = self.submit(self.host, 1)
        self.assertEqual(self.submit(self.host, 1), first)
        second = self.submit(self.peer, 2)
        self.assertEqual(sync(self.peer, self.stream)["frames"], 2)
        self.assertEqual(sync(self.reader, self.stream)["frames"], 2)
        self.assertEqual(
            self.host.activity(self.stream), self.reader.activity(self.stream)
        )
        self.assertEqual(sync(self.peer, self.stream)["frames"], 0)
        self.assertEqual(digest(self.reader.activity(self.stream)[1]["event"]), second)
        with self.assertRaises(ValueError):
            self.submit(self.reader, 3)

    def test_offline_retry(self):
        for n in range(23):
            self.submit(self.host, n)
        for n in range(12):
            self.submit(self.peer, n)
        self.host.exchange(self.peer.device, self.peer.request(self.stream))
        peer = Node(self.peer.home)
        self.assertEqual(sync(peer, self.stream)["frames"], 35)
        self.assertEqual(self.host.activity(self.stream), peer.activity(self.stream))
        self.assertEqual(len(peer.request(self.stream)["events"]), 0)
        with self.assertRaises(ValueError):
            self.submit(peer, 2, text="changed")

    def test_revoke(self):
        self.submit(self.host, 1)
        sync(self.peer, self.stream)
        request = self.peer.request(self.stream)
        self.host.revoke(self.stream, self.peer.device)
        self.submit(self.host, 2)
        with self.assertRaises(ValueError):
            self.host.exchange(self.peer.device, request)
        with self.assertRaises((ValueError, OSError)):
            sync(self.peer, self.stream)
        self.assertEqual(len(self.peer.activity(self.stream)), 1)
        sync(self.reader, self.stream)
        self.assertEqual(len(self.reader.activity(self.stream)), 2)
        self.reader.leave(self.stream)
        with self.assertRaises(ValueError):
            sync(self.reader, self.stream)

    def test_renewal_requires_new_invite_and_drops_stale_writes(self):
        first = self.host.exchange(self.peer.device, self.peer.request(self.stream))
        for n in (1, 2):
            self.submit(self.peer, n)
            stale = self.peer.request(self.stream)
            self.host.revoke(self.stream, self.peer.device)
            invite = self.host.invite(
                self.stream, self.peer.contact, consent=True, collaborate=True
            )
            self.assertNotEqual(invite["generation"], stale.get("generation"))
            self.assertEqual(
                invite,
                self.host.invite(
                    self.stream, self.peer.contact, consent=True, collaborate=True
                ),
            )
            with self.assertRaises(ValueError):
                self.host.exchange(self.peer.device, stale)
            with self.assertRaises((ValueError, OSError)):
                sync(self.peer, self.stream)
            self.assertFalse(self.host.activity(self.stream))
            self.peer.leave(self.stream)
            self.peer.subscribe(
                "work",
                invite,
                self.endpoint,
                publisher=self.host.device,
                consent=True,
                contribute=True,
            )
            with self.assertRaises(ValueError):
                self.peer.accept(self.stream, first)
            self.assertFalse(self.peer.request(self.stream)["events"])
            first = self.host.exchange(self.peer.device, self.peer.request(self.stream))
            self.assertEqual(sync(self.peer, self.stream)["frames"], 0)
        self.submit(self.peer, 3)
        self.assertEqual(sync(self.peer, self.stream)["frames"], 1)
        self.assertEqual(len(self.host.activity(self.stream)), 1)

    def test_tampering(self):
        self.submit(self.host, 1)
        self.submit(self.host, 2)
        reply = self.host.exchange(self.peer.device, self.peer.request(self.stream))
        reply["frames"][-1]["event"]["text"] = "modified"
        with self.assertRaises(InvalidSignature):
            self.peer.accept(self.stream, reply)
        self.assertEqual(self.peer.activity(self.stream), [])
        other = self.host.create("work", "different", "curated", consent=True)
        with self.assertRaises(ValueError):
            self.host.exchange(
                self.peer.device, self.peer.request(self.stream) | {"stream": other}
            )
        self.submit(self.peer, 3)
        with self.assertRaises(ValueError):
            self.host.exchange(self.reader.device, self.peer.request(self.stream))
        self.assertEqual(len(self.host.activity(self.stream)), 2)

    def test_consent(self):
        other = self.node("d")
        with self.assertRaises(ValueError):
            self.host.create("work", "test", "automatic", consent=False)
        invite = self.host.invite(self.stream, other.contact, consent=True)
        with self.assertRaises(ValueError):
            self.reader.inspect(invite)
        with self.assertRaises(InvalidSignature):
            other.inspect(invite | {"mode": "conversation"})
        with self.assertRaises(ValueError):
            other.subscribe(
                "work",
                invite,
                self.endpoint,
                publisher=self.host.device,
                consent=True,
                contribute=True,
            )
        with self.assertRaises(ValueError):
            other.subscribe(
                "work", invite, self.endpoint, publisher=self.peer.device, consent=True
            )
        with self.assertRaises(ValueError):
            self.submit(self.host, 1, kind="turn")
        (self.peer.home / "projects.json").write_text(
            json.dumps({"work": str(self.host.home / "checkout")})
        )
        with self.assertRaises(ValueError):
            sync(self.peer, self.stream)

    def test_corrections(self):
        original = self.submit(self.host, 1, text="FAILED\nAPI_KEY=secretXYZ")
        sync(self.peer, self.stream)
        with self.assertRaises(ValueError):
            self.submit(self.peer, 2, supersedes=original)
        self.submit(self.host, 3, supersedes=original)
        sync(self.peer, self.stream)
        rows = self.peer.activity(self.stream)
        self.assertNotIn("secretXYZ", str(rows))
        self.assertEqual(rows[-1]["event"]["supersedes"], original)

    def test_conversation_consent_and_projection(self):
        import time
        from unittest.mock import patch

        from tape import drive_activity
        from tape import transcripts as tr

        stream = self.host.create("work", "messages", "conversation", consent=True)
        root = self.host.binding("work")
        stamp = time.time()
        with patch.object(Path, "home", return_value=self.base):
            with tr.connect(tr.archive_path(self.base), write=True) as db:
                rows = []
                for i, (text, folder, t, role) in enumerate(
                    [
                        ("Before", root, 1, "user"),
                        ("Elsewhere", root + "/nested", stamp, "user"),
                        ("Private system", root, stamp, "system"),
                        ("ok\nAPI_KEY=secretXYZ", root, stamp, "user"),
                        ("reply", root, stamp, "assistant"),
                        ("Result", root, stamp, "tool_result"),
                    ]
                ):
                    rows.append(
                        tr.turn(
                            folder,
                            "codex",
                            "hidden-sid",
                            i,
                            t,
                            role,
                            text,
                            json.dumps(
                                {
                                    "payload": {"content": text},
                                    "private": "hidden-native",
                                }
                            ),
                        )
                    )
                tr.append(db, rows)
            self.assertEqual(drive_activity.collect(self.host, stream), 0)
            (self.host.home / "setup.json").write_text('{"full_history":true}')
            self.assertEqual(drive_activity.collect(self.host, stream), 3)
            self.assertEqual(drive_activity.collect(self.host, stream), 0)
            rows = self.host.activity(stream)
            for hidden in (
                "Before",
                "Elsewhere",
                "Private system",
                "secretXYZ",
                "hidden-sid",
                "hidden-native",
                root,
            ):
                self.assertNotIn(hidden, str(rows))
            self.assertIn("REDACTED", str(rows))
            self.assertIn("Result", str(rows))

    def test_paired_hooks_preserve_foreign_commands(self):
        from tape.client_settings import paired_hooks

        foreign = {"hooks": [{"type": "command", "command": "elsewhere"}]}
        before = json.dumps({"hooks": {"PreToolUse": [foreign]}, "other": 1}).encode()
        run = "/Applications/My Tape/run"
        self.assertEqual(paired_hooks(before, run, existing_only=True), before)
        after = paired_hooks(before, run)
        hooks = json.loads(after)["hooks"]
        self.assertEqual(hooks["PreToolUse"][0], foreign)
        self.assertEqual(hooks["PreToolUse"][1]["matcher"], "^(Edit|apply_patch)$")
        self.assertEqual(
            hooks["PreToolUse"][1]["hooks"], hooks["UserPromptSubmit"][0]["hooks"]
        )
        self.assertEqual(paired_hooks(after, run), after)
        self.assertEqual(
            json.loads(paired_hooks(after, run, remove=True)), json.loads(before)
        )

    def test_paired_edit_context(self):
        import subprocess
        import sys
        import time

        stream = self.host.create("work", "review", "automatic", consent=True)
        invite = self.host.invite(stream, self.peer.contact, consent=True)
        self.peer.subscribe(
            "work", invite, self.endpoint, publisher=self.host.device, consent=True
        )
        from tape import auto_attempts as aa
        from tape.drive_activity import fingerprint

        self.host.publish(
            stream,
            kind="attempt",
            source="1",
            agent="claude",
            observed=time.time(),
            text="Private peer prose must stay out of the hook.",
            conditions={
                "outcome": "reverted",
                "file": "client.py",
                "edits": ".".join(
                    fingerprint(stream, "client.py", k)
                    for k in aa.change_keys("timeout = 4", "timeout = 8")
                ),
            },
        )
        sync(self.peer, stream)

        def invoke(tool, args):
            event = {
                "cwd": self.peer.binding("work"),
                "hook_event_name": "PreToolUse",
                "tool_name": tool,
                "tool_input": args,
            }
            result = subprocess.run(
                [sys.executable, "-m", "tape.studio", str(self.peer.home), "prompt"],
                input=json.dumps(event),
                capture_output=True,
                check=True,
                text=True,
                timeout=5,
            )
            return json.loads(result.stdout)

        edit = {
            "file_path": "client.py",
            "old_string": "timeout = 4",
            "new_string": "timeout = 8",
        }
        command = "*** Begin Patch\n*** Update File: client.py\n@@\n-timeout = 4\n+timeout = 8\n*** End Patch"
        expected = invoke("Edit", edit)
        detail = expected["hookSpecificOutput"]
        self.assertEqual(set(detail), {"hookEventName", "additionalContext"})
        self.assertEqual(detail["hookEventName"], "PreToolUse")
        self.assertIn(stream[:12] + " #1", detail["additionalContext"])
        self.assertNotIn("Private peer", str(detail))
        for field in ("command", "input", "patch"):
            self.assertEqual(invoke("apply_patch", {field: command}), expected)
        self.assertEqual(
            invoke("apply_patch", {"command": command.replace("8", "6")}), {}
        )
        self.assertEqual(invoke("Bash", {"command": command}), {})
        self.assertEqual(invoke("apply_patch", {"command": None}), {})
        self.assertEqual(invoke("Edit", edit | {"file_path": "other.py"}), {})

    def test_subdirectory_recall_respects_project_boundaries(self):
        import contextlib
        import io
        import time
        from unittest.mock import patch

        from tape import attempt_hook
        from tape import auto_attempts as aa
        from tape.drive_activity import fingerprint
        from tape.studio import hook_response

        stream = self.host.create("work", "review", "automatic", consent=True)
        invite = self.host.invite(stream, self.peer.contact, consent=True)
        self.peer.subscribe(
            "work", invite, self.endpoint, publisher=self.host.device, consent=True
        )
        file = "lib/client.py"
        self.host.publish(
            stream,
            kind="attempt",
            source="1",
            agent="claude",
            observed=time.time(),
            text="Reversal",
            conditions={
                "outcome": "reverted",
                "file": file,
                "edits": ".".join(
                    fingerprint(stream, file, k)
                    for k in aa.change_keys("timeout = 4", "timeout = 8")
                ),
            },
        )
        sync(self.peer, stream)
        root = Path(self.peer.binding("work"))
        folder = root / "lib"
        folder.mkdir()
        args = {
            "file_path": "client.py",
            "old_string": "timeout = 4",
            "new_string": "timeout = 8",
        }
        event = {
            "cwd": str(folder),
            "hook_event_name": "PreToolUse",
            "tool_name": "Edit",
            "tool_input": args,
        }

        def run(cwd=folder, name="client.py"):
            return hook_response(
                self.peer.home,
                event
                | {"cwd": str(cwd), "tool_input": args | {"file_path": str(name)}},
            )

        expected = run()
        self.assertIn("hookSpecificOutput", expected)
        self.assertEqual(run(root, file), expected)
        self.assertEqual(run(folder, root / file), expected)
        self.assertEqual(run(root), {})
        self.assertEqual(run(self.base, root / file), {})
        self.assertEqual(run(folder, "../lib/client.py"), {})
        command = "*** Begin Patch\n*** Update File: client.py\n@@\n-timeout = 4\n+timeout = 8\n*** End Patch"
        packet = event | {
            "tool_name": "apply_patch",
            "tool_input": {"command": command},
        }
        out = io.StringIO()
        with (
            patch.object(
                attempt_hook.sys,
                "stdin",
                buffer=io.BytesIO(json.dumps(packet).encode()),
            ),
            contextlib.redirect_stdout(out),
        ):
            attempt_hook.main(self.peer.home)
        self.assertEqual(json.loads(out.getvalue()), expected)
        (folder / ".git").write_text("gitdir: elsewhere")
        self.assertEqual(run(), {})
        self.assertEqual(run(root, file), {})
        (folder / ".git").unlink()
        (folder / ".git").mkdir()
        self.assertEqual(run(), {})
        (folder / ".git").rmdir()
        config = self.peer.home / "projects.json"
        config.write_text(json.dumps({"work": str(root), "other": str(folder)}))
        self.assertEqual(run(), {})
        self.assertEqual(run(root, file), {})
        config.write_text(json.dumps({"work": str(root)}))
        folder.rmdir()
        folder.symlink_to(self.base)
        self.assertEqual(run(), {})
        self.assertEqual(run(root, file), {})

    def test_cite_only_current_failure_on_same_edit(self):
        import time
        from unittest.mock import patch

        from tape import auto_attempts as aa
        from tape import drive_activity as live

        stream = self.host.create("work", "qa", "automatic", consent=True)
        invite = self.host.invite(stream, self.peer.contact, consent=True)
        self.peer.subscribe(
            "work", invite, self.endpoint, publisher=self.host.device, consent=True
        )

        with patch.object(Path, "home", return_value=self.base):
            trace = aa.Trace("codex", "opaque-session", self.host.binding("work"))
            trace.ts = time.time()
            trace.turn = 1
            trace.edit("client.py", "before", "first")
            trace.turn = 2
            trace.tool("Bash", {"command": "pytest"}, "1 failed in 0.1s", False)
            trace.turn = 3
            trace.edit("client.py", "first", "before")
            trace.turn = 4
            trace.edit("client.py", "before", "second")
            trace.turn = 5
            trace.edit("client.py", "second", "before")
            aa.save(self.base, trace)
            self.assertEqual(live.collect(self.host, stream), 3)
        sync(self.peer, stream)

        def warn(value):
            return live.prompt_note(
                self.peer.home,
                {
                    "cwd": self.peer.binding("work"),
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Edit",
                    "tool_input": {
                        "file_path": "client.py",
                        "old_string": "before",
                        "new_string": value,
                    },
                },
            )

        self.assertIn("check failed (#1)", warn("first"))
        self.assertNotIn("check failed", warn("second"))
        events = live.timeline(self.peer, stream)["events"]
        self.assertEqual(events[1]["conditions"]["failed_source"], events[0]["source"])
        self.assertNotIn("opaque-session", str(events))
        self.host.publish(
            stream,
            kind="finding",
            source="correction",
            agent="owner",
            text="Test result withdrawn",
            observed=time.time(),
            supersedes=events[0]["id"],
        )
        sync(self.peer, stream)
        self.assertNotIn("check failed", warn("first"))
        self.assertIn("reversed", warn("first"))

    def test_proactive(self):
        import time
        from unittest.mock import patch

        from tape import auto_attempts as aa
        from tape import drive_activity

        stream = self.host.create("work", "qa", "automatic", consent=True)
        invite = self.host.invite(stream, self.peer.contact, consent=True)
        self.peer.subscribe(
            "work", invite, self.endpoint, publisher=self.host.device, consent=True
        )
        with patch.object(Path, "home", return_value=self.base):
            trace = aa.Trace("claude", "private-session", self.host.binding("work"))
            trace.ts = time.time()
            trace.prompt("Try on board=x4pro")
            trace.edit("screen.py", "before", "after")
            trace.turn = 2
            trace.prompt("Ghosting increased, revert that.")
            trace.turn = 3
            trace.edit("screen.py", "after", "before")
            aa.save(self.base, trace)
            self.assertEqual(drive_activity.collect(self.host, stream), 2)
            self.assertEqual(drive_activity.collect(self.host, stream), 0)
        sync(self.peer, stream)
        received = drive_activity.read(self.peer.home, "work", stream)
        self.assertIn("ghosting increased", str(received))
        self.assertNotIn("private-session", str(received))

        def hook(prompt):
            return drive_activity.prompt_note(
                self.peer.home, {"cwd": self.peer.binding("work"), "prompt": prompt}
            )

        self.assertIn("#2", hook("Try screen.py board=x4pro"))

        def preedit(value):
            return drive_activity.prompt_note(
                self.peer.home,
                {
                    "cwd": self.peer.binding("work"),
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Edit",
                    "tool_input": {
                        "file_path": "screen.py",
                        "old_string": "before",
                        "new_string": value,
                    },
                },
            )

        self.assertIn("#2", preedit("after"))

        from tape.studio import hook_response, prompt_notes

        prompt_event = {
            "cwd": self.peer.binding("work"),
            "session_id": "distinct-session-1",
            "hook_event_name": "UserPromptSubmit",
            "prompt": "Try screen.py board=x4pro",
        }
        self.assertIn("subscription", prompt_notes(self.peer.home, prompt_event))
        self.assertIn("hookSpecificOutput", hook_response(self.peer.home, prompt_event))
        edit_event = {
            "cwd": prompt_event["cwd"],
            "session_id": prompt_event["session_id"],
            "hook_event_name": "PreToolUse",
            "tool_name": "Edit",
            "tool_input": {
                "file_path": "screen.py",
                "old_string": "before",
                "new_string": "after",
            },
        }
        self.assertEqual(hook_response(self.peer.home, edit_event), {})
        self.assertIn(
            "hookSpecificOutput",
            hook_response(
                self.peer.home, edit_event | {"session_id": "distinct-session-2"}
            ),
        )
        self.assertNotIn(b"distinct-session", self.peer.store.read_bytes())
        self.assertIsNone(preedit("something else"))
        self.assertNotIn(aa.digest("before"), str(received))
        for q in (
            "Try screen.py board=x4",
            "Try screen.py",
            "Try other.py board=x4pro",
            "Explain screen.py board=x4pro",
        ):
            self.assertIsNone(hook(q))
        with self.assertRaises(ValueError):
            drive_activity.read(self.peer.home, "elsewhere", stream)

    def test_forked_corrections(self):
        from tape.drive_activity import timeline

        a = self.submit(self.host, 1)
        for n in [2, 3]:
            self.submit(self.host, n, supersedes=a)
        sync(self.peer, self.stream)

        def superseded(**kw):
            return timeline(self.peer, self.stream, query="case 1", **kw)["events"][0][
                "superseded_by"
            ]

        self.assertEqual(superseded(as_of=1), [])
        self.assertEqual(superseded(as_of=2), [2])
        self.assertEqual(superseded(), [2, 3])
        rows = timeline(self.peer, self.stream)["events"]
        self.assertEqual([item["basis"] for item in rows], ["statement"] * 3)
        self.assertEqual([item["supersedes_sequence"] for item in rows], [None, 1, 1])

    def test_wrong_listener(self):
        stream = self.host.create("work", "wrong", "curated", consent=True)
        invite = self.host.invite(stream, self.peer.contact, consent=True)
        other = self.reader.create("work", "other", "curated", consent=True)
        self.reader.invite(other, self.peer.contact, consent=True)
        with listen(self.reader) as addr:
            self.peer.subscribe(
                "work", invite, addr, publisher=self.host.device, consent=True
            )
            with self.assertRaises(OSError):
                sync(self.peer, stream)

    def test_checkpoint(self):
        import secrets

        from tape.drive_snapshot import snapshot, verify

        password = secrets.token_urlsafe(32)
        self.submit(self.host, 1, text="private observation")
        sync(self.peer, self.stream)
        with self.assertRaises(ValueError):
            snapshot(self.peer, self.stream, password)
        blob = snapshot(self.host, self.stream, password)
        self.assertNotIn(b"private observation", blob)
        self.submit(self.host, 2)
        self.assertEqual(
            verify(blob, password, self.host.device, self.stream),
            self.peer.activity(self.stream),
        )
        with self.assertRaises(ValueError):
            verify(blob, password, self.reader.device, self.stream)

    def test_checkpoint_catchup_preserves_outbox(self):
        import secrets

        from tape.drive_snapshot import import_checkpoint, snapshot

        pw = secrets.token_urlsafe(32)

        def load(blob):
            return import_checkpoint(self.peer, self.stream, blob, pw, consent=True)

        self.submit(self.host, 1)
        old = snapshot(self.host, self.stream, pw)
        self.assertEqual(load(old), {"imported": 1, "sequence": 1, "checkpoint": 1})
        self.assertEqual(load(old)["imported"], 0)
        self.submit(self.peer, 2)
        # Publisher accepted the first item, but the acknowledgement was lost.
        self.host.exchange(self.peer.device, self.peer.request(self.stream))
        remaining = self.submit(self.peer, 3)
        for i in range(4, 18):
            self.submit(self.host, i)
        fresh = snapshot(self.host, self.stream, pw)
        self.assertEqual(load(fresh)["imported"], 15)
        self.assertEqual(load(old), {"imported": 0, "sequence": 16, "checkpoint": 1})
        self.assertEqual(
            [digest(e) for e in self.peer.request(self.stream)["events"]], [remaining]
        )
        self.submit(self.host, 18)
        self.assertEqual(sync(self.peer, self.stream)["frames"], 2)
        self.assertEqual(
            self.host.activity(self.stream), self.peer.activity(self.stream)
        )
        self.assertEqual(
            import_checkpoint(self.reader, self.stream, fresh, pw, consent=True)[
                "imported"
            ],
            16,
        )
        with self.assertRaises(ValueError):
            self.submit(self.reader, 19)

    def test_checkpoint_import_fails_closed(self):
        import secrets
        import shutil

        import pyrage

        from tape.drive_snapshot import import_checkpoint, snapshot

        pw = secrets.token_urlsafe(32)
        # Two independently signed histories from the same publisher identity.
        clone = self.base / "fork"
        shutil.copytree(self.host.home, clone)
        fork = Node(clone)
        self.submit(self.host, 1)
        sync(self.peer, self.stream)
        self.submit(fork, 2)
        self.submit(fork, 3)
        bad = snapshot(fork, self.stream, pw)
        before = self.peer.activity(self.stream)
        with self.assertRaises(ValueError):
            import_checkpoint(self.peer, self.stream, bad, pw, consent=True)
        self.assertEqual(before, self.peer.activity(self.stream))
        valid = snapshot(self.host, self.stream, pw)
        with self.assertRaises(ValueError):
            import_checkpoint(self.peer, self.stream, valid, pw, consent=False)
        with self.assertRaises(ValueError):
            import_checkpoint(self.host, self.stream, valid, pw, consent=True)
        with self.assertRaises(pyrage.DecryptError):
            import_checkpoint(self.peer, self.stream, valid, pw + "x", consent=True)
        with self.assertRaises(pyrage.DecryptError):
            import_checkpoint(self.peer, self.stream, valid[:-1], pw, consent=True)
        self.peer.leave(self.stream)
        with self.assertRaises(ValueError):
            import_checkpoint(self.peer, self.stream, valid, pw, consent=True)

    def test_resume_after_unsubscribe(self):
        self.submit(self.host, 1)
        sync(self.peer, self.stream)
        self.peer.leave(self.stream)
        self.submit(self.host, 2)
        invite = self.host.invite(
            self.stream, self.peer.contact, consent=True, collaborate=True
        )
        self.peer.subscribe(
            "work", invite, self.endpoint, publisher=self.host.device, consent=True
        )
        self.assertEqual(sync(self.peer, self.stream)["frames"], 1)
        with self.assertRaises(ValueError):
            self.submit(self.peer, 3)

    def test_rejoin_invalidates_inflight_capture(self):
        import time

        with self.peer.db() as db:
            old = self.peer.profile(db, self.stream)["started"]
        self.peer.leave(self.stream)
        invite = self.host.invite(
            self.stream, self.peer.contact, consent=True, collaborate=True
        )
        self.peer.subscribe(
            "work",
            invite,
            self.endpoint,
            publisher=self.host.device,
            consent=True,
            contribute=True,
        )
        with self.assertRaises(ValueError):
            self.submit(self.peer, 1, observed=time.time(), capture_started=old)
        self.assertFalse(self.peer.request(self.stream)["events"])

    def test_project_replacement(self):
        root = self.peer.home / "checkout"
        root.rename(root.with_name("retired"))
        root.mkdir()
        with self.assertRaises(ValueError):
            self.peer.request(self.stream)


class AgentSync(unittest.TestCase):
    def setUp(self):
        import os
        from unittest.mock import patch

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(root)))
        self.home = root / ".local/share/tape-local"
        self.home.mkdir(parents=True)
        (self.home / "personal.json").write_text("{}")
        (root / "checkout").mkdir()
        (self.home / "projects.json").write_text(
            json.dumps({"work": str(root / "checkout")})
        )
        self.node = Node(self.home)

    def test_finding_basis_and_correction_history(self):
        from tape.drive_service import Service
        from tape.studio import handle

        service = Service(self.home)
        self.addCleanup(service.close)
        stream = self.node.create("work", "screen", "curated", consent=True)
        request = {
            "action": "publish",
            "stream": stream,
            "consent": True,
            "text": "Possible thermal drift",
            "basis": "hypothesis",
            "environment": "Cold start",
            "revision": "v1",
        }
        for extra in (
            {"basis": "verified"},
            {"revision": "a" * 161},
            {"environment": "API_KEY=secretXYZ"},
            {"consent": False},
        ):
            with self.assertRaises(ValueError):
                service.handle(request | extra)
        self.assertFalse(self.node.activity(stream))
        original = service.handle(request)["event"]
        service.handle(
            request
            | {
                "text": "Measured drift on warm start",
                "environment": "Warm start",
                "revision": "v2",
                "basis": "observation",
                "supersedes": original,
            }
        )

        def page(**filters):
            return handle(
                self.home,
                {
                    "action": "subscription",
                    "filters": {"scope": "work", "stream": stream, **filters},
                },
            )["events"]

        earlier = page(as_of=1)[0]
        self.assertEqual(earlier["basis"], "hypothesis")
        self.assertEqual(earlier["superseded_by"], [])
        self.assertEqual(page(query="Cold start")[0]["superseded_by"], [2])
        later = page(after=1)[0]
        self.assertEqual(later["basis"], "observation")
        self.assertEqual(later["conditions"]["revision"], "v2")
        self.assertEqual(later["supersedes_sequence"], 1)
        self.assertEqual(later["supersedes"], original)

    def test_agent_sync_requires_owner_consent(self):
        from unittest.mock import patch

        from tape.drive_background import during_session, enabled
        from tape.drive_service import Service

        service = Service(self.home)
        self.addCleanup(service.close)
        self.assertFalse(enabled(self.home))
        req = {"action": "agent_sync", "enabled": True}
        with self.assertRaises(ValueError):
            service.handle(req)
        self.assertFalse(enabled(self.home))
        service.handle(req | {"consent": True})
        self.assertTrue(service.overview()["agent_sync"])
        with patch("tape.drive_background.watch") as worker:
            for agent, read_only in (("hermes", False), ("codex", True)):
                with during_session(self.home, agent, read_only):
                    pass
            worker.assert_not_called()
        service.handle(req | {"consent": True, "enabled": False})
        self.assertFalse(enabled(self.home))

    def test_headless_sync(self):
        import time

        from tape.drive_background import configure, during_session

        root = self.home.parent / "publisher"
        root.mkdir()
        (root / "projects.json").write_bytes((self.home / "projects.json").read_bytes())
        publisher = Node(root)
        stream = publisher.create("work", "demo", "curated", consent=True)
        endpoint = self.enterContext(listen(publisher))
        invite = publisher.invite(stream, self.node.contact, consent=True)
        self.node.subscribe(
            "work", invite, endpoint, publisher=publisher.device, consent=True
        )
        publisher.publish(
            stream,
            kind="finding",
            text="first",
            source="1",
            agent="owner",
            observed=1234,
        )
        with during_session(self.home, "codex", False):
            time.sleep(0.2)
            self.assertFalse(self.node.activity(stream))
            configure(self.home, True)
            deadline = time.monotonic() + 8
            while not self.node.activity(stream) and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertEqual(len(self.node.activity(stream)), 1)

    def test_stalled_peer_does_not_block_another_stream(self):
        import threading
        import time
        from unittest.mock import patch

        from tape.drive_service import Service

        root = self.home.parent / "publisher"
        root.mkdir()
        (root / "projects.json").write_bytes((self.home / "projects.json").read_bytes())
        publisher = Node(root)
        endpoint = self.enterContext(listen(publisher))
        streams = []
        for label in ("slow", "fast"):
            stream = publisher.create("work", label, "curated", consent=True)
            invite = publisher.invite(stream, self.node.contact, consent=True)
            self.node.subscribe(
                "work", invite, endpoint, publisher=publisher.device, consent=True
            )
            publisher.publish(
                stream,
                kind="finding",
                text=label,
                source="1",
                agent="owner",
                observed=1234,
            )
            streams.append(stream)
        stalled = threading.Event()
        release = threading.Event()
        calls = []

        def exchange(node, stream, **kwargs):
            calls.append(stream)
            if stream == streams[0]:
                stalled.set()
                if not release.wait(8):
                    raise TimeoutError
            return sync(node, stream, **kwargs)

        with patch("tape.drive_service.sync", side_effect=exchange):
            service = Service(self.home)
            try:
                self.assertTrue(stalled.wait(2))
                deadline = time.monotonic() + 3
                while (
                    not self.node.activity(streams[1]) and time.monotonic() < deadline
                ):
                    time.sleep(0.05)
                self.assertTrue(self.node.activity(streams[1]))
                self.assertFalse(self.node.activity(streams[0]))
                service.wake.set()
                time.sleep(0.2)
                self.assertEqual(calls.count(streams[0]), 1)
            finally:
                release.set()
                service.close()
            self.assertTrue(self.node.activity(streams[0]))
