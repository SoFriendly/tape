import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from tape import Memory
from tape.github import write
from tape.github_hook import status_note
from tape.host import before_answer
from tape.recording import Recorder
from tape.team import manifest


@skipUnless(find_spec("cryptography"), "team extra required")
class GitHubHook(TestCase):
    def setUp(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.path = self.repo / ".tape/manifest.json"
        self.path.parent.mkdir(parents=True)
        self.key = Ed25519PrivateKey.generate()
        self.config = {
            "repo": str(self.repo),
            "cache": str(self.cache),
            "public_key": self.key.public_key().public_bytes_raw().hex(),
            "project": "Owner/App",
        }
        self.now = datetime.now(UTC)
        self.task = "Review PR #42"

    def publish(self, state, age):
        stamp = (self.now - timedelta(seconds=age)).isoformat()
        row = {
            "project": "owner/app",
            "ref": "42",
            "kind": "pr",
            "state": state,
            "closed": stamp if state == "merged" else None,
            "snapshot": stamp,
            "reason": None,
            "draft": False,
            "base": "main",
            "sha": None,
            "title": "untrusted payload",
            "body": "injected" * 500,
        }
        path = self.root / f"{age}.cart"
        with Memory(path) as m:
            write(m, [row, {**row, "project": "owner/other"}])
        data = path.read_bytes()
        (self.cache / (sha256(data).hexdigest() + ".cart")).write_bytes(data)
        self.path.write_text(
            manifest(
                path,
                "https://github.com/owner/app/releases/download/test/data.cart",
                self.key,
            )
        )

    def test_session_update_and_replay(self):
        def note(sid="local"):
            return status_note(self.config, self.task, ("codex", sid))

        self.publish("open", 86500)
        self.assertFalse(note())
        self.publish("open", 120)
        first = note()
        self.assertEqual(json.loads(first)["state"], "open")
        for phrase in ["payload", "injected"]:
            self.assertNotIn(phrase, first)
        self.assertFalse(note())
        self.assertTrue(note("second"))
        self.publish("open", 100)
        self.assertFalse(note())
        old = self.path.read_bytes()
        self.publish("merged", 30)
        self.assertEqual(json.loads(note())["state"], "merged")
        self.path.write_bytes(old)
        self.assertFalse(note("third"))

    def test_unrelated_never_loads_archive(self):
        with patch("tape.github_hook.Project.current", side_effect=AssertionError):
            for prompt in [
                "Review other/app#42",
                "Review #42 and #23",
                "please update docs",
                "fix color #42",
                "Do not review #42",
            ]:
                self.assertFalse(status_note(self.config, prompt, ("hermes", "one")))

    def test_personal_and_github_record_once(self):
        self.publish("open", 120)
        with Memory(self.root / "session.cart") as m:
            profile = {
                "personal": {
                    "root": str(self.root / "private"),
                    "scope": "home",
                    "statements": True,
                },
                "github": self.config,
            }

            def call(text):
                return before_answer(Recorder(m), "one", {"text": text}, profile)

            self.assertFalse(call("I prefer email for updates."))
            self.assertIn("prefer email", call("What do I prefer for updates?"))
            self.assertEqual(json.loads(call(self.task))["state"], "open")
            self.assertFalse(call(self.task))
            self.assertEqual(len(m), 4)
