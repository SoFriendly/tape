import json
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from tape import auto_attempts as aa
from tape import drive_activity as live
from tape import experiment
from tape.drive_stream import Node
from tape.drive_transport import listen, sync
from tape.studio import ingest, prompt_notes


class Experiments(TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.user))
        self.root = str(self.user / "checkout")
        Path(self.root).mkdir()
        self.trace = aa.Trace("claude", "opaque", self.root)
        self.trace.ts = time.time()
        self.cmd = "python bench_sync.py"

    def run_tool(self, output, cmd=None, ok=True):
        self.trace.turn += 1
        self.trace.tool("Bash", {"command": cmd or self.cmd}, output, ok)

    def edit(self):
        self.trace.turn += 1
        self.trace.edit("sync.py", "delta_cache=False", "delta_cache=True")

    def test_project_boundaries_and_invalid_comparisons(self):
        for out, cmd, ok in [
            ("sync: 1.3s", "python other_bench.py", True),
            ("sync: 1.3s", "echo sync: 1.3s", True),
            ("sync: 1.3s", self.cmd, False),
            ("sync: 1.3ms", self.cmd, True),
            ("sync: 4.1s", self.cmd, True),
            ("sync: 4.2s", self.cmd, True),
            ("sync: 0s", self.cmd, True),
            ("sync: 1.3s\nprivate", self.cmd, True),
            ("sync: 1.3s\nsync: 5s", self.cmd, True),
            ("startup: 1.3s", self.cmd, True),
        ]:
            self.trace = aa.Trace("claude", "opaque", self.root)
            self.trace.ts = time.time()
            self.run_tool("sync: 4.1s")
            self.edit()
            self.run_tool(out, cmd, ok)
            self.assertFalse(self.trace.cards)
        for boundary in ("prompt", "git", "second edit", "expired", "workdir"):
            self.trace = aa.Trace("claude", "opaque", self.root)
            self.trace.ts = time.time()
            self.run_tool("sync: 4.1s")
            if boundary == "prompt":
                self.trace.prompt("new task")
            elif boundary == "git":
                self.run_tool("", "git switch feature")
            elif boundary == "second edit":
                self.edit()
            elif boundary == "workdir":
                self.trace.tool(
                    "Bash",
                    {"command": self.cmd, "workdir": "/elsewhere"},
                    "sync: 2s",
                    True,
                )
            else:
                self.trace.ts += 1801
            self.edit()
            self.run_tool("sync: 1.3s")
            self.assertFalse(self.trace.cards, boundary)

    def test_codex_pass_and_failure(self):
        self.edit()
        for output, ok in [
            ("7 passed in 1.2s", None),
            ("7 passed in 1.2s", False),
            ("FAILED\n7 passed in 1.2s", True),
        ]:
            self.run_tool(output, "pytest -q", ok)
        self.assertFalse(self.trace.cards)
        self.run_tool(
            "Exit code: 0\nOutput:\n....... [100%]\n7 passed in 1.2s", "pytest -q"
        )
        self.assertEqual(self.trace.cards[0]["result"], {"passed": "7"})
        self.assertNotIn("merged", str(self.trace.cards))
        self.assertIsNone(
            experiment.improvement(
                {"metric": "sync", "before": "2", "after": "1; leak", "unit": "s"}
            )
        )

    def test_consent_window_and_private_warnings(self):
        from tape import attempt_hook

        home = self.user / ".local/share/tape-local"
        home.mkdir(parents=True)
        (home / "projects.json").write_text(json.dumps({"work": self.root}))
        host = Node(home)
        self.run_tool("sync: 4.1s")
        self.edit()
        stream = host.create("work", "approved", "automatic", consent=True)
        self.trace.ts = time.time()
        self.run_tool("sync: 1.3s")
        self.run_tool("3 passed in 0.3s", "pytest -q")
        self.assertEqual(len(self.trace.cards), 2)
        aa.save(self.user, self.trace)
        self.assertEqual(live.collect(host, stream), 0)
        self.assertIsNone(
            attempt_hook.match(
                self.root,
                {"hook_event_name": "UserPromptSubmit", "prompt": "Edit sync.py"},
                self.trace.cards,
                time.time(),
            )
        )

    def test_codex_command_and_patch(self):
        path = self.user / "history.jsonl"
        rows = [{"type": "session_meta", "payload": {"cwd": self.root}}]
        for i, seconds in enumerate(["4.1", "1.3"]):
            if i:
                rows.extend(
                    [
                        {
                            "type": "custom_tool_call",
                            "call_id": "edit",
                            "name": "apply_patch",
                            "input": "*** Begin Patch\n*** Update File: sync.py\n@@\n-delta_cache=False\n+delta_cache=True\n*** End Patch",
                        },
                        {
                            "type": "custom_tool_call_output",
                            "call_id": "edit",
                            "output": "Success. Updated the following files:",
                        },
                    ]
                )
            rows.extend(
                [
                    {
                        "type": "function_call",
                        "call_id": str(i),
                        "name": "exec_command",
                        "arguments": json.dumps({"cmd": self.cmd}),
                    },
                    {
                        "type": "function_call_output",
                        "call_id": str(i),
                        "output": f"Process exited with code 0\nOutput:\nsync: {seconds}s",
                    },
                ]
            )
        path.write_text(
            json.dumps(rows[0])
            + "\n"
            + "".join(
                json.dumps(
                    {
                        "timestamp": "2026-01-02T00:00:01Z",
                        "type": "response_item",
                        "payload": item,
                    }
                )
                + "\n"
                for item in rows[1:]
            )
        )
        (card,) = aa.traces(path, "codex", [self.root])[0].cards
        self.assertEqual(card["evidence"]["baseline_turn"], 2)
        self.assertEqual(card["evidence"]["edit_turn"], 4)
        self.assertEqual(card["evidence"]["turn"], 6)
        self.assertEqual(card["result"]["feature"], "delta_cache")

    def test_live_handoff(self):
        home = self.user / ".local/share/tape-local"
        peer_home = self.user / "peer"
        other = self.user / "other"
        other.mkdir()
        for path, folder in [(home, self.root), (peer_home, str(other))]:
            path.mkdir(parents=True)
            (path / "projects.json").write_text(json.dumps({"work": folder}))
        host, peer = Node(home), Node(peer_home)
        stream = host.create("work", "demo", "automatic", consent=True)
        curated = host.create("work", "approved", "curated", consent=True)
        endpoint = self.enterContext(listen(host))
        peer.subscribe(
            "work",
            host.invite(stream, peer.contact, consent=True),
            endpoint,
            publisher=host.device,
            consent=True,
        )
        path = self.user / ".claude/projects/fixture.jsonl"
        path.parent.mkdir(parents=True)

        def log(kind, content):
            row = {
                "type": kind,
                "cwd": self.root,
                "timestamp": datetime.now(UTC).isoformat(),
                "message": {"content": content},
            }
            with path.open("a") as f:
                print(json.dumps(row), file=f)

        def tool(name, args, output, error=False):
            log(
                "assistant",
                [{"type": "tool_use", "id": "call", "name": name, "input": args}],
            )
            log(
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": "call",
                        "content": output,
                        "is_error": error,
                    }
                ],
            )

        log("user", "os=linux private instructions")
        tool("Bash", {"command": self.cmd}, "sync: 4.1s")
        tool(
            "Edit",
            {
                "file_path": "sync.py",
                "old_string": "delta_cache=False",
                "new_string": "delta_cache=True",
            },
            "private edit result",
        )
        tool("Bash", {"command": self.cmd}, "sync: 1.3s")
        tool("Bash", {"command": "pytest -q"}, "7 passed in 1.2s")

        def capture():
            self.assertEqual(ingest(home, {"work": self.root}, self.user)["errors"], 0)
            self.assertEqual(live.collect(host, curated), 0)
            live.collect(host, stream)
            self.assertEqual(live.collect(host, stream), 0)
            sync(peer, stream)

        capture()
        capture()
        cards = aa.read(self.user, self.root)
        self.assertEqual(len(cards), 2)
        self.assertNotIn("private", json.dumps(cards))
        result = live.read(peer_home, "work", stream, query="delta cache")
        self.assertEqual(len(result["events"]), 1)
        event = result["events"][0]
        self.assertEqual(event["author"], host.device)
        self.assertEqual(event["conditions"]["os"], "linux")
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn(cards[0]["evidence"]["session"], json.dumps(result))
        self.assertEqual(event["conditions"]["file"], "sync.py")
        request = {
            "cwd": str(other),
            "hook_event_name": "UserPromptSubmit",
            "session_id": "fresh",
            "prompt": "Can we speed up the sync?",
        }
        note = prompt_notes(peer_home, request, deliver=True)["subscription"]
        self.assertIn("sync 4.1s → 1.3s after enabling delta cache", note)
        self.assertNotIn("subscription", prompt_notes(peer_home, request, deliver=True))
        for text in (
            "Fix sync.py",
            "How does sync work?",
            "Can we speed up the build?",
            "Don't optimize sync",
        ):
            self.assertIsNone(live.prompt_note(peer_home, request | {"prompt": text}))
        self.assertIsNone(live.prompt_note(peer_home, request | {"cwd": self.root}))
        tool("Bash", {"command": "pytest test_batching.py"}, "1 failed in 0.1s", True)
        capture()
        self.assertIn("a check failed", live.prompt_note(peer_home, request))
        tool("Bash", {"command": "git restore sync.py"}, "")
        capture()
        self.assertIn("reversed", live.prompt_note(peer_home, request))
