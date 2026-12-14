from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import compose
from tape.review import Findings, archive_bytes


class Compose(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.audience = "example/reader"
        self.first = {
            "audience": self.audience,
            "format": "reviewed-v1",
            "subject": "reader_panel",
            "field": "refresh_result",
            "value": "Draft earlier result",
            "observed": 1,
        }
        self.second = self.first | {
            "subject": "chapter_list",
            "value": "Keep this finding",
        }
        self.third = self.first | {
            "subject": "book_index",
            "value": "Remove this finding",
        }
        self.base = self.write("base", self.first, self.second, self.third)
        self.updated = self.first | {"value": "Corrected finding", "observed": 2}
        self.fourth = self.first | {"subject": "progress_bar", "value": "New finding"}
        self.extra = self.write("extra", self.updated, self.fourth)
        self.target = self.root / "new.cart"
        self.edits = {
            "include": [self.extra],
            "remove": [("book_index", "refresh_result")],
            "replace": [("reader_panel", "refresh_result")],
        }
        self.args = self.base, self.audience

    def write(self, name, *rows):
        path = self.root / name
        path.write_bytes(archive_bytes(list(rows), rows[0]["audience"]))
        return path

    def test_whole_snapshot(self):
        with self.extra.open("ab") as f:
            f.write(b"unrelated-trailing-data")
        card = compose.preview(*self.args, **self.edits)
        self.assertEqual(card["previous"], [self.first, self.third])
        self.assertEqual(card["findings"], [self.updated, self.second, self.fourth])
        options = dict(self.edits, approval=card["approval"], output=self.target)
        digest = compose.export(*self.args, **options)
        raw = self.target.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), digest)
        self.assertNotIn(b"unrelated-trailing-data", raw)
        self.assertNotIn(self.third["value"].encode(), raw)
        before = Findings.load(*self.args)
        result = Findings.load(self.target, self.audience)
        self.assertEqual(result.rows, card["findings"])
        self.assertEqual(
            result.read_turn(digest, 1), result.evidence("chapter list refresh result")
        )
        self.assertNotIn("value", str(result.catalog()))
        with self.assertRaises(FileExistsError):
            compose.export(*self.args, **options)
        for key, turn in [
            (before.digest, 0),
            (digest, True),
            (digest, -1),
            (digest, 3),
        ]:
            with self.assertRaises(ValueError):
                result.read_turn(key, turn)

    def test_inputs_bound(self):
        card = compose.preview(*self.args, **self.edits)
        opts = dict(self.edits, approval=card["approval"], output=self.target)
        with self.assertRaises(ValueError):
            compose.export(*self.args, **(opts | {"remove": []}))
        self.write("base", self.first, self.second, self.third | {"observed": 3})
        with self.assertRaises(ValueError):
            compose.export(*self.args, **opts)
        self.write("base", self.first, self.second, self.third)
        self.write("extra", self.updated | {"value": "Other"}, self.fourth)
        with self.assertRaises(ValueError):
            compose.export(*self.args, **opts)
        self.assertFalse(self.target.exists())

    def test_conflicts(self):
        alias = self.write("alias", self.first | {"subject": "Reader-Panel"})
        other = self.write("other", self.first | {"audience": "other"})
        for edits in [
            {},
            {"include": [alias]},
            {"include": [other]},
            {"include": [self.extra]},
            {"replace": self.edits["replace"]},
            {"remove": [("absent", "status")]},
            self.edits | {"remove": self.edits["replace"]},
            self.edits | {"include": [self.extra, self.extra]},
            {
                "remove": [
                    (r["subject"], r["field"])
                    for r in (self.first, self.second, self.third)
                ]
            },
        ]:
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                compose.preview(*self.args, **edits)
