import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from tape import Personal
from tape.review import export, preview

if find_spec("pyrage"):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from pyrage import decrypt, x25519

    from tape.sealed import Reader, plan, receive, seal


@skipUnless(find_spec("pyrage"), "requires team extra")
class TestSealed(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "team.sealed"
        self.archive = self.root / "approved.cart"
        self.key = Ed25519PrivateKey.generate()
        self.publisher = self.key.public_key().public_bytes_raw().hex()
        self.member = x25519.Identity.generate()
        self.other = x25519.Identity.generate()
        self.audience = "org/device"
        self.question = "What is unit 42 status?"
        self.make_archive("verified")
        self.args = self.archive, self.audience, 1, [str(self.member.to_public())]
        self.approval = plan(*self.args)["approval"]

    def make_archive(self, value):
        personal = Personal(self.root, "local")
        personal.observe(
            "unit_42",
            {"status": value, "private": "do not publish"},
            agent="lab",
            session_id="private-only",
            turn=3,
            timestamp=2 if self.archive.exists() else 1,
        )
        args = personal, self.audience, [self.question]
        self.archive.unlink(missing_ok=True)
        export(*args, approval=preview(*args)["approval"], output=self.archive)

    def reader(self, identity=None, minimum=1, publisher=None, audience=None):
        return Reader(
            self.path,
            audience or self.audience,
            minimum,
            self.root / "cache",
            publisher or self.publisher,
            str(identity or self.member),
        )

    def bundle(self, revision, identity=None):
        args = (*self.args[:2], revision, [str((identity or self.member).to_public())])
        path = self.root / "transfer"
        seal(*args, approval=plan(*args)["approval"], key=self.key, output=path)
        raw = path.read_bytes()
        path.unlink()
        return raw

    def install(self, raw, cache="cache", minimum=1):
        return receive(
            raw, self.path, self.audience, minimum, self.root / cache, self.publisher
        )

    def test_delivery(self):
        from cryptography.exceptions import InvalidSignature

        first = self.bundle(1)
        with self.assertRaises(ValueError):
            self.install(first, minimum=2)
        self.assertFalse(self.path.exists())
        self.assertTrue(self.install(first)["changed"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.install(first)["changed"])
        for bad in (
            b"bad",
            first + b"!",
            self.bundle(1),
            first.replace(b"org/device", b"org/broken"),
        ):
            with self.assertRaises((ValueError, InvalidSignature)):
                self.install(bad)
            self.assertEqual(self.path.read_bytes(), first)
        reader = self.reader()
        self.assertEqual(reader.evidence(self.question)["finding"]["value"], "verified")
        second = self.bundle(2, self.other)
        self.assertEqual(self.install(second)["revision"], 2)
        with self.assertRaises(ValueError):
            reader.evidence(self.question)
        self.assertEqual(
            self.reader(self.other).evidence(self.question)["source"]["revision"], 2
        )
        with self.assertRaises(ValueError):
            self.install(first, cache="empty")
        self.assertEqual(self.path.read_bytes(), second)
        self.path.unlink()
        with self.assertRaises(ValueError):
            self.install(first)
        self.assertFalse(self.path.exists())

    def test_destination_safety(self):
        raw = self.bundle(1)
        self.path.symlink_to(self.archive)
        with self.assertRaises(ValueError):
            self.install(raw)
        self.path.unlink()
        self.path.write_bytes(b"unrelated")
        with self.assertRaises(ValueError):
            self.install(raw)
        self.assertEqual(self.path.read_bytes(), b"unrelated")

    def test_interrupted_install(self):
        from unittest.mock import patch

        first, second = self.bundle(1), self.bundle(2)
        self.install(first)
        with patch("os.replace", side_effect=OSError), self.assertRaises(OSError):
            self.install(second)
        self.assertEqual(self.path.read_bytes(), first)
        with self.assertRaises(ValueError):
            self.reader().evidence(self.question)
        self.assertTrue(self.install(second)["changed"])
        self.assertEqual(self.reader().evidence(self.question)["source"]["revision"], 2)

    def inbox(self, source):
        from tape.drive_inbox import Inbox

        return Inbox(
            source, self.path, self.audience, 1, self.root / "cache", self.publisher
        )

    def test_watch_and_withdrawal(self):
        source = self.root / "incoming"
        inbox = self.inbox(source)
        self.assertEqual(inbox.poll(), {"status": "waiting"})
        self.assertIsNone(inbox.poll())
        first = self.bundle(1)
        source.write_bytes(first)
        self.assertTrue(inbox.poll()["changed"])
        self.assertIsNone(inbox.poll())
        self.assertFalse(self.inbox(source).poll()["changed"])
        reader = self.reader()
        self.assertIsNotNone(reader.evidence(self.question))
        source.unlink()
        self.assertEqual(inbox.poll()["status"], "waiting")
        self.assertIsNotNone(reader.evidence(self.question))
        source.write_bytes(first[:-1])
        self.assertEqual(inbox.poll()["status"], "rejected")
        self.assertIsNone(inbox.poll())
        self.assertEqual(self.path.read_bytes(), first)
        withdrawal = self.root / "withdrawn"
        cmd = [
            sys.executable,
            "-I",
            "-m",
            "tape.review",
            "sealed-withdraw",
            "--audience",
            self.audience,
            "--revision",
            "2",
            "--output",
            str(withdrawal),
        ]
        digest = (
            subprocess.check_output(
                cmd, input=self.key.private_bytes_raw().hex().encode()
            )
            .decode()
            .strip()
        )
        withdrawal.replace(source)
        self.assertEqual(inbox.poll()["sha256"], digest)
        self.assertIsNone(reader.evidence(self.question))
        catalog = reader.current().catalog()
        self.assertTrue(catalog["withdrawn"])
        self.assertFalse(catalog["fields"])
        source.write_bytes(first)
        self.assertEqual(inbox.poll()["status"], "rejected")
        self.assertIsNone(reader.evidence(self.question))
        source.write_bytes(self.bundle(3))
        self.assertEqual(inbox.poll()["revision"], 3)
        self.assertEqual(reader.evidence(self.question)["source"]["revision"], 3)

    def test_watch_limits_and_retry(self):
        from unittest.mock import patch

        with self.assertRaises(ValueError):
            self.inbox(self.path)
        source = self.root / "incoming"
        inbox = self.inbox(source)
        for interval in [0, -1, float("nan"), 4000]:
            with self.assertRaises(ValueError):
                next(inbox.events(interval))
        source.symlink_to(self.archive)
        self.assertEqual(inbox.poll()["status"], "rejected")
        source.unlink()
        source.write_bytes(self.bundle(1))
        with patch("tape.drive_inbox._read", side_effect=OSError):
            self.assertEqual(inbox.poll()["status"], "retrying")
            self.assertIsNone(inbox.poll())
        self.assertEqual(inbox.poll()["status"], "accepted")
        self.path.unlink()
        self.assertTrue(inbox.poll()["changed"])

    def test_approval(self):
        for args in [
            (*self.args[:2], 2, self.args[3]),
            (*self.args[:3], [str(self.other.to_public())]),
        ]:
            with self.assertRaises(ValueError):
                seal(*args, approval=self.approval, key=self.key, output=self.path)
        for members in [[], self.args[3] * 2, ["bad"]]:
            with self.assertRaises(ValueError):
                plan(*self.args[:3], members)
        self.make_archive("revised")
        with self.assertRaises(ValueError):
            seal(*self.args, approval=self.approval, key=self.key, output=self.path)
        self.assertFalse(self.path.exists())

    def test_rebuild_and_integrity(self):
        with closing(sqlite3.connect(self.archive)) as db, db:
            db.execute("create table extra(secret text)")
            db.execute("insert into extra values('canary-dont-send')")
        self.assertIn(b"canary-dont-send", self.archive.read_bytes())
        kwargs = {"approval": self.approval, "key": self.key, "output": self.path}
        digest = seal(*self.args, **kwargs)
        with self.assertRaises(FileExistsError):
            seal(*self.args, **kwargs)
        raw = self.path.read_bytes()
        self.assertNotIn(
            b"canary-dont-send", decrypt(raw.split(b"\n", 2)[2], [self.member])
        )
        for reader in [
            self.reader(self.other),
            self.reader(minimum=2),
            self.reader(publisher="00" * 32),
            self.reader(audience="other"),
        ]:
            with self.assertRaisesRegex(ValueError, "unavailable"):
                reader.evidence(self.question)
        reader = self.reader()
        for bad in [
            raw[:-1],
            raw + b"!",
            b"bad",
            raw.replace(b"org/device", b"org/device2"),
        ]:
            self.path.write_bytes(bad)
            with self.assertRaises(ValueError):
                reader.evidence(self.question)
        self.path.write_bytes(raw)
        self.assertEqual(
            reader.evidence(self.question)["source"]["bundle_sha256"], digest
        )
        self.path.unlink()
        seal(*self.args, **kwargs)
        with self.assertRaises(ValueError):
            reader.evidence(self.question)

    def test_cli(self):
        cmd = [sys.executable, "-I", "-m", "tape.review"]
        args = [
            "--archive",
            str(self.archive),
            "--audience",
            self.audience,
            "--revision",
            "1",
            "--recipient",
            self.args[3][0],
        ]
        card = json.loads(subprocess.check_output(cmd + ["plan", *args]))
        subprocess.check_output(
            cmd
            + [
                "seal",
                *args,
                "--approve",
                card["approval"],
                "--output",
                str(self.path),
            ],
            input=self.key.private_bytes_raw().hex().encode(),
        )
        source = [
            "--sealed",
            str(self.path),
            "--audience",
            self.audience,
            "--minimum-revision",
            "1",
            "--cache",
            str(self.root / "cache"),
        ]
        env = {
            "TAPE_TEAM_PUBLIC_KEY": self.publisher,
            "TAPE_TEAM_IDENTITY": str(self.member),
        }
        hit = json.loads(
            subprocess.check_output(cmd + ["read", *source, self.question], env=env)
        )
        self.assertEqual(hit["finding"]["value"], "verified")
        for prompt, expected in [(self.question, True), ("Hello", False)]:
            ctx = json.loads(
                subprocess.check_output(
                    cmd + ["hook", *source],
                    env=env,
                    input=json.dumps({"prompt": prompt}).encode(),
                )
            )
            self.assertEqual("verified" in ctx["context"], expected)
