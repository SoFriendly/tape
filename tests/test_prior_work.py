import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import transcripts as tr
from tape.studio import hook_response


class PriorWork(TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.user))
        self.home = self.user / ".local/share/tape-studio"
        self.home.mkdir(parents=True)
        self.project = self.user / "app"
        self.project.mkdir()
        self.projects = {"app": str(self.project)}
        for name, value in [
            ("projects", self.projects),
            ("setup", {"full_history": True}),
            ("personal", {"claude-code": False}),
        ]:
            (self.home / (name + ".json")).write_text(json.dumps(value))
        path = self.user / ".codex/sessions/session.jsonl"
        path.parent.mkdir(parents=True)
        rows = [
            {"type": "session_meta", "payload": {"id": "old", "cwd": str(self.project)}}
        ]
        for payload in [
            {
                "type": "message",
                "role": "assistant",
                "content": "Quartz renderer eviction was reverted after a blank frame. API_KEY=hiddenCredential",
            },
            {
                "type": "custom_tool_call",
                "name": "apply_patch",
                "input": "*** Begin Patch\n*** Update File: engine.py\n@@\n-mode = 0\n+mode = 23\n*** End Patch",
            },
        ]:
            rows.append(
                {
                    "type": "response_item",
                    "timestamp": "2026-01-01T01:00:00Z",
                    "payload": payload,
                }
            )
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.assertEqual(
            tr.scan(self.user, self.projects, all_history=True)["updated_turns"], 2
        )
        self.event = {
            "cwd": str(self.project),
            "transcript_path": str(self.user / ".claude/projects/new.jsonl"),
            "session_id": "new",
            "hook_event_name": "UserPromptSubmit",
        }

    def hook(self, **extra):
        return (
            hook_response(self.home, self.event | extra)
            .get("hookSpecificOutput", {})
            .get("additionalContext", "")
        )

    def test_discovery_requires_masked_client_grant_and_live_root(self):
        (self.home / "projects.json").write_text("{}")
        (self.home / "discovered.json").write_text(json.dumps(self.projects))
        policy = self.home / "roots.json"
        policy.write_text(json.dumps({"roots": [str(self.user)]}))
        prompt = "Quartz renderer eviction?"
        self.assertFalse(self.hook(prompt=prompt))
        (self.home / "discovery-readers.json").write_text('["claude-code"]')
        self.assertEqual(tr.read_projects(self.home, "claude-code", raw=False), self.projects)
        self.assertFalse(tr.read_projects(self.home, "codex", raw=False))
        self.assertFalse(tr.read_projects(self.home, "claude-code", raw=True))
        self.assertIn("page_read", self.hook(prompt=prompt))
        policy.write_text(json.dumps({"roots": [str(self.user)], "exclude": ["app"]}))
        self.assertFalse(self.hook(prompt=prompt, session_id="later"))
        self.assertFalse(tr.read_projects(self.home, "claude-code", raw=False))

    def test_cross_agent(self):
        for i, prompt in enumerate(
            (
                "Quartz renderer eviction?",
                "Eviction in the quartz renderer again",
                "renderer quartz",
            )
        ):
            note = self.hook(prompt=prompt, session_id=str(i))
            self.assertIn("codex", note)
            self.assertNotIn("blank", note)
            self.assertNotIn("hiddenCredential", note)
            page = re.search(r"page_id=([a-f0-9]{64})", note)[1]
            with tr.connect(tr.archive_path(self.user)) as db:
                result = tr.page_read(db, self.projects, "app", page, navigate=True)
            self.assertIn("blank frame", result["text"])
            self.assertNotIn("hiddenCredential", result["text"])
            self.assertFalse(self.hook(prompt=prompt, session_id=str(i)))

    def test_pre_edit_without_named_task(self):
        self.assertFalse(self.hook(prompt="Let's give it another go"))
        for name, new, hit in [
            ("other.py", "mode = 23", False),
            ("engine.py", "mode = 24", False),
            ("engine.py", "mode = 23", True),
        ]:
            note = self.hook(
                hook_event_name="PreToolUse",
                tool_name="Edit",
                tool_input={
                    "file_path": name,
                    "old_string": "mode = 0",
                    "new_string": new,
                },
            )
            self.assertEqual(bool(note), hit)

    def test_scoped_and_opt_in(self):
        prompt = "Quartz renderer eviction"
        for change in [
            {"cwd": str(self.user)},
            {"session_id": "old"},
            {"transcript_path": ""},
            {"transcript_path": str(self.user / ".codex/sessions/new.jsonl")},
        ]:
            self.assertFalse(self.hook(prompt=prompt, **change))
        (self.home / "personal.json").write_text("{}")
        self.assertFalse(self.hook(prompt=prompt))
        (self.home / "personal.json").write_text('{"claude-code":false}')
        (self.home / "setup.json").write_text("{}")
        self.assertFalse(self.hook(prompt=prompt))
