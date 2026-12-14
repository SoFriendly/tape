import json
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from tape import Memory, Personal
from tape.review import Findings, export, preview
from tape.team import Project, manifest


class TestReview(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.personal = Personal(self.root, "private-lab")
        self.path = self.root / "team.cart"
        self.questions = ["Which panel type is on unit 42?", "What is unit 42 status?"]
        self.args = (self.personal, "org/device", self.questions)
        self.observe("rejected", 1)
        self.observe("passed", 2)

    def observe(self, status, stamp):
        self.personal.observe(
            "unit_42",
            {"status": status, "panel_type": "eink", "note": "unselected"},
            agent="lab",
            session_id="check-owner",
            turn=3,
            timestamp=stamp,
        )

    def package(self, path):
        card = preview(*self.args)
        return export(*self.args, approval=card["approval"], output=path)

    def test_isolation(self):
        card = preview(*self.args)
        digest = self.package(self.path)
        findings = Findings.load(self.path, "org/device")
        self.assertEqual(findings.rows, card["findings"])
        self.assertEqual(
            findings.evidence(self.questions[1])["source"],
            {"sha256": digest, "turn": 1},
        )
        for q in [
            "unit 42 note",
            "unit 43 status",
            "unit 42 status before",
            "When did unit 42 status last change?",
            "unit 42 panel type and status",
        ]:
            self.assertIsNone(findings.evidence(q))
        with Memory(self.path, read_only=True) as m:
            self.assertEqual(len(m), 2)
            self.assertEqual(
                m._store.db.execute(
                    "select count(*) from sqlite_master where name='tool_outputs'"
                ).fetchone()[0],
                0,
            )
            all_rows = json.dumps([m[i] for i in range(len(m))])
        for omitted in [
            "rejected",
            "unselected",
            "check-owner",
            "private-lab",
            card["private_sources"][0]["session"],
        ]:
            self.assertNotIn(omitted, all_rows)
        with self.assertRaises(ValueError):
            Findings.load(self.path, "org/other")
        with self.assertRaises(FileExistsError):
            self.package(self.path)

    def test_changes_need_new_approval(self):
        card = preview(*self.args)
        for args in [
            (self.personal, "elsewhere", self.questions),
            (self.personal, "org/device", self.questions[:1]),
        ]:
            with self.assertRaises(ValueError):
                export(*args, approval=card["approval"], output=self.path)
        self.observe("corrected", 3)
        with self.assertRaises(ValueError):
            export(*self.args, approval=card["approval"], output=self.path)
        self.assertFalse(self.path.exists())

    def test_reject_invalid_card(self):
        for queries in [[], self.questions * 2, ["unit 42 missing"]]:
            with self.assertRaises(ValueError):
                preview(self.personal, "org/device", queries)
        self.observe("password: test", 4)
        with self.assertRaises(ValueError):
            preview(*self.args)

    @skipUnless(find_spec("cryptography"), "team extra required")
    def test_signed_refresh(self):
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = Ed25519PrivateKey.generate()
        project = Project(
            self.root,
            key.public_key(),
            self.root / "cache",
            findings_audience="org/device",
        )
        project.path.parent.mkdir()
        project.cache.mkdir()
        for i in [3, 4]:
            self.observe(str(i), i)
            path = self.root / f"{i}.cart"
            digest = self.package(path)
            path.rename(project.cache / (digest + ".cart"))
            project.path.write_text(
                manifest(
                    project.cache / (digest + ".cart"),
                    f"https://github.com/org/device/releases/download/{i}/findings.cart",
                    key,
                )
            )
            self.assertEqual(
                project.current().evidence("unit 42 status")["finding"]["value"], str(i)
            )
        project.path.write_text(
            project.path.read_text().replace("org/device", "org/other")
        )
        with self.assertRaises(InvalidSignature):
            project.current()
