import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import approved, drive_review, local_history
from tape.review import Findings
from tape.studio import ingest


class DriveReview(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        source = self.home / ".claude/projects/sandbox.jsonl"
        source.parent.mkdir(parents=True)
        self.source = source
        self.secret = "Private unrelated project detail"
        self.lines = [
            "The left gate is still locked",
            "The left gate is not still locked",
            self.secret,
        ]
        source.write_text(
            "".join(
                json.dumps(
                    {
                        "type": "user",
                        "message": {"content": text},
                        "cwd": "/book",
                        "timestamp": f"2026-01-01T00:00:0{i}Z",
                    }
                )
                + "\n"
                for i, text in enumerate(self.lines)
            )
        )
        projects = {"book": "/book"}
        (self.home / "projects.json").write_text(json.dumps(projects))
        ingest(self.home, projects, self.home)
        pin = patch.object(Path, "home", return_value=self.home)
        pin.start()
        self.addCleanup(pin.stop)
        row = local_history.browse(self.home, "book", dialogue=True)["rows"][-1]
        self.req = {
            "scope": "book",
            "key": row["review_key"],
            "audience": "demo/story",
            "subject": "west_path",
            "field": "gate_status",
            "summary": "Access restored on the second attempt.",
        }

    def test_exact_public_row_only(self):
        card = drive_review.prepare(self.home, **self.req)
        self.assertEqual([s["quote"] for s in card["private_sources"]], self.lines[:2])
        self.assertEqual(
            card["finding"]["observed"],
            card["private_sources"][1]["source"]["timestamp"],
        )
        blob = drive_review.download(self.home, approval=card["approval"], **self.req)
        for text in [
            *self.lines,
            card["approval"],
            self.req["key"],
            card["private_sources"][0]["source"]["session"],
        ]:
            self.assertNotIn(text.encode(), blob)
        archive = Findings.from_bytes(blob, self.req["audience"])
        self.assertEqual(archive.rows, [card["finding"]])
        self.assertEqual(
            archive.evidence(card["question"])["finding"]["value"], self.req["summary"]
        )
        self.assertFalse(approved.recall(self.home, "book")["topics"])

    def test_short_sdk_revision(self):
        summary = "SDK 99690558 contains the change. Device build unknown."
        card = drive_review.prepare(self.home, **(self.req | {"summary": summary}))
        self.assertEqual(card["finding"]["value"], summary)
        with self.assertRaises(ValueError):
            drive_review.prepare(
                self.home, **(self.req | {"summary": "Call 5551234567"})
            )

    def test_recheck(self):
        card = drive_review.prepare(self.home, **self.req)
        for delta in [
            {"audience": "org/team"},
            {"summary": "A new summary"},
            {"field": "other"},
            {"subject": "other"},
            {"key": "f" * 64},
        ]:
            with self.assertRaises(ValueError):
                drive_review.download(
                    self.home, approval=card["approval"], **(self.req | delta)
                )
        self.source.write_text(
            self.source.read_text().replace("not still locked", "unavailable")
        )
        with self.assertRaises(ValueError):
            drive_review.download(self.home, approval=card["approval"], **self.req)

    def test_reject_bad_fields(self):
        for delta in [
            {"summary": self.lines[0]},
            {"summary": "look in /Users/person"},
            {"summary": "password hidden"},
            {"summary": "foo@bar.com"},
            {"field": "after"},
            {"subject": "invalid name"},
            {"summary": "test\ntext"},
            {"summary": None},
        ]:
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                drive_review.prepare(self.home, **(self.req | delta))
