import json
import os
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from tape.host import project_snapshot
from tape.personal import Personal
from tape.review import export, preview
from tape.revisions import release
from tape.team import Project, manifest


@skipUnless(find_spec("cryptography"), "team extra required")
class TestRevisions(TestCase):
    def setUp(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "checkout"
        self.cache = self.root / "trusted"
        self.key = Ed25519PrivateKey.generate()
        self.audience = "demo/team"
        self.project = Project(
            self.repo,
            self.key.public_key(),
            self.cache,
            findings_audience=self.audience,
        )
        self.path = self.project.path
        self.path.parent.mkdir(parents=True)
        self.config = {
            "repo": str(self.repo),
            "cache": str(self.cache),
            "public_key": self.key.public_key().public_bytes_raw().hex(),
            "audience": self.audience,
            "minimum_revision": 1,
        }
        personal = Personal(self.root / "private", "local")
        personal.observe(
            "device",
            {"status": "green"},
            agent="coder",
            session_id="demo",
            turn=3,
            timestamp=1,
        )
        self.question = "What is the device status?"
        args = (personal, self.audience, [self.question])
        self.archive = self.root / "demo.cart"
        export(*args, approval=preview(*args)["approval"], output=self.archive)
        self.url = "https://github.com/demo/team/releases/download/1/demo.cart"
        self.first = release(
            self.key, self.audience, 1, archive=self.archive, url=self.url
        )
        self.path.write_text(self.first)

    def test_cross_process_state(self):
        with patch("tape.team.urlopen") as get:
            get.return_value.__enter__.return_value.read.return_value = (
                self.archive.read_bytes()
            )
            self.assertEqual(
                self.project.current().evidence(self.question)["finding"]["value"],
                "green",
            )
            self.assertEqual(
                project_snapshot(self.config).digest, self.project.current().digest
            )
            get.assert_called_once()
        self.path.write_text(release(self.key, self.audience, 2))
        self.assertIsNone(project_snapshot(self.config).evidence(self.question))
        for old in (
            self.first,
            manifest(self.archive, self.url, self.key),
            release(self.key, self.audience, 2, archive=self.archive, url=self.url),
        ):
            self.path.write_text(old)
            with self.assertRaisesRegex(ValueError, "Stale or conflicting"):
                self.project.current()

    def test_host_neutral_hook(self):
        from hashlib import sha256

        def hook(prompt):
            result = subprocess.check_output(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "tape.review",
                    "hook",
                    "--repo",
                    str(self.repo),
                    "--cache",
                    str(self.cache),
                    "--minimum-revision",
                    "1",
                    "--audience",
                    self.audience,
                ],
                input=json.dumps(
                    {"prompt": prompt, "repo": "/ignored", "audience": "wrong"}
                ),
                text=True,
                env={**os.environ, "TAPE_TEAM_PUBLIC_KEY": self.config["public_key"]},
            )
            return json.loads(result)["context"]

        digest = sha256(self.archive.read_bytes()).hexdigest()
        self.cache.mkdir()
        (self.cache / (digest + ".cart")).write_bytes(self.archive.read_bytes())
        note = hook(self.question)
        self.assertIn("green", note)
        self.assertIn(digest, note)
        self.assertNotIn("coder", note)
        self.assertFalse(hook("What is the device price?"))
        self.path.write_text(release(self.key, self.audience, 2))
        self.assertFalse(hook(self.question))
        self.path.unlink()
        self.assertFalse(hook("Let's start."))

    def test_invalid_and_stale(self):
        from cryptography.exceptions import InvalidSignature

        with patch("tape.team.urlopen") as get:
            for config in (
                {"minimum_revision": 2},
                {"minimum_revision": False},
                {"audience": "other"},
                {"cache": str(self.repo / "cache")},
            ):
                with self.assertRaises(ValueError):
                    project_snapshot({**self.config, **config})
            data = json.loads(self.first)
            data["payload"] = data["payload"].replace('"revision": 1', '"revision": 8')
            self.path.write_text(json.dumps(data))
            with self.assertRaises(InvalidSignature):
                project_snapshot(self.config)
            get.assert_not_called()
        self.path.write_text(release(self.key, self.audience, 1))
        self.assertIsNone(project_snapshot(self.config).evidence(self.question))

    def test_offline_correction(self):
        self.path.write_text(
            release(self.key, self.audience, 2, archive=self.archive, url=self.url)
        )
        with (
            patch("tape.team.urlopen", side_effect=TimeoutError),
            self.assertRaises(TimeoutError),
        ):
            project_snapshot(self.config)
        self.path.write_text(self.first)
        with self.assertRaisesRegex(ValueError, "Stale"):
            project_snapshot(self.config)

    def test_never_sign_hidden_transcript_bytes(self):
        with self.archive.open("ab") as f:
            f.write(b"private transcript")
        with self.assertRaises(ValueError):
            release(self.key, self.audience, 2, archive=self.archive, url=self.url)
