import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape.codex_hook import dispatch
from tape.peer import page
from tape.personal import Personal


class TestCodexHook(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.logs = self.root / "logs"
        self.repo.mkdir()
        self.logs.mkdir()
        self.path = self.logs / "rollout-t-s1.jsonl"
        self.private = self.root / "private"
        self.memory = Personal(self.private, "demo")
        self.config = self.root / "policy.json"
        self.policy = {
            "model": "test-model",
            "provider": "local",
            "scope": "demo",
            "statements": True,
        }
        self.settings = {
            "projects": {str(self.repo): self.policy},
            "root": str(self.private),
            "logs": str(self.logs),
        }
        self.config.write_text(json.dumps(self.settings))
        self.config.chmod(0o600)
        self.meta = {
            "source": "exec",
            "id": "s1",
            "cwd": str(self.repo),
            "model_provider": "local",
        }
        self.event = {
            "model": "test-model",
            "cwd": str(self.repo),
            "session_id": "s1",
            "transcript_path": str(self.path),
            "hook_event_name": "Stop",
        }
        self.q = "What did we decide for the parser?"
        self.write()

    def write(self, **kw):
        rows = [{"type": "session_meta", "payload": {**self.meta, **kw}}]
        for role, text in [
            ("user", "We chose Rust for the parser."),
            ("assistant", "We chose Python for the parser."),
        ]:
            rows.append(
                {
                    "type": "response_item",
                    "timestamp": "2026-12-01T05:00:00Z",
                    "payload": {
                        "type": "message",
                        "role": role,
                        "content": [{"type": "input_text", "text": text}],
                    },
                }
            )
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def query(self, **kwargs):
        return dispatch(
            self.config,
            {
                **self.event,
                "hook_event_name": "UserPromptSubmit",
                "prompt": self.q,
                **kwargs,
            },
        )

    def test_dedupe_and_citation(self):
        self.assertFalse(self.query())
        for _ in range(2):
            self.assertFalse(dispatch(self.config, self.event))
        self.assertEqual(len(page(self.memory, 0, None)["rows"]), 1)
        note = self.query(scope="injected")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Rust", note)
        self.assertNotIn("Python", note)
        self.assertEqual(json.loads(note[note.index("{") :])["source"]["turn"], 1)
        self.assertFalse(self.query(prompt="What did we decide for the serializer?"))

    def test_wrong_origin(self):
        dispatch(self.config, self.event)
        for key, value in [
            ("cwd", str(self.root)),
            ("model", "other"),
            ("session_id", "s2"),
            ("hook_event_name", "other"),
        ]:
            self.assertFalse(self.query(**{key: value}))
        for changed in [
            {"source": {"subagent": "x"}},
            {"model_provider": "remote"},
            {"cwd": str(self.root)},
            {"id": "other"},
        ]:
            self.write(**changed)
            self.assertFalse(self.query())
        self.write()
        self.config.chmod(0o644)
        self.assertFalse(self.query())

    def test_no_unrequested_quotes(self):
        self.policy.pop("statements")
        self.config.write_text(json.dumps(self.settings))
        dispatch(self.config, self.event)
        self.assertFalse(self.query())

    def test_location_action_with_pinned_origin(self):
        from tape.statements import extract

        self.policy["locations"] = ["bench"]
        self.config.write_text(json.dumps(self.settings))
        self.memory.observe(
            *extract("The blue tablet is on the bench.", ["bench"]),
            agent="helper",
            session_id="other",
            turn=1,
            timestamp=1,
        )
        prompt = "Flash this via the bench"
        self.assertFalse(self.query(prompt=prompt))
        self.policy["location_max_age_seconds"] = 3600
        self.config.write_text(json.dumps(self.settings))
        self.assertFalse(self.query(prompt=prompt, model="external"))
        note = self.query(prompt=prompt)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("stale", note)
        self.assertNotIn("tablet", note)
        self.assertFalse(self.query(prompt=prompt))
