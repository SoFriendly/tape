from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import github, github_dense
from tape.event_pages import dump
from tape.memory import Memory


class DenseArchive(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "packed.cart"
        row = {
            "project": "Org/App",
            "ref": "42",
            "kind": "pr",
            "title": "Snow ☃",
            "body": "alpha\nbeta\x00",
            "state": "open",
            "created": "2020",
            "updated": "2021",
            "sha": None,
            "snapshot": "today",
            "worm_v1": ["a" * 64],
        }
        commit = dict(
            row,
            kind="commit",
            ref="b" * 40,
            sha="b" * 40,
            parents=["c" * 40],
            updated="2020",
        )
        del commit["worm_v1"]
        self.rows = [
            row,
            commit,
            dict(row, ref="43", updated="2020", worm_v1=None),
            dict(commit, sha=None, updated=None),
            dict(row, project="org/other"),
        ]

    def test_repack(self):
        original = self.root / "original.cart"
        with Memory(original) as db:
            github.write(db, self.rows)
        report = github.pack(original, self.path, dense=True)
        self.assertEqual(report["verified"], len(self.rows))
        with self.assertRaises(FileExistsError):
            github.pack(original, self.path, dense=True)
        decoded = github.History.load(self.path)
        self.addCleanup(decoded.db.close)
        self.assertEqual(dump(decoded.rows), dump(self.rows))
        selected = github.History.from_cached(
            self.path.read_bytes(), reference=("org/app", "42")
        )
        self.addCleanup(selected.db.close)
        self.assertEqual(selected.rows, [self.rows[0]])
        dest = self.root / "back.cart"
        github.pack(self.path, dest, indexed=True)
        restored = github.History.load(dest)
        self.addCleanup(restored.db.close)
        self.assertEqual(dump(restored.rows), dump(self.rows))

    def test_reject_corruption_and_expansion(self):
        github_dense.write_new(self.path, self.rows)
        raw = self.path.read_bytes()
        for bad in [
            raw[:-1],
            raw + b"x",
            raw + raw,
            raw[:8] + bytes(32) + raw[40:],
            raw[:41] + b"invalid" + raw[48:],
        ]:
            with self.assertRaises(ValueError):
                github_dense.decode(bad)
        with patch.object(github_dense, "MAX_RAW", 128), self.assertRaises(ValueError):
            github_dense.decode(raw)
        with patch.object(github_dense, "MAX_ROWS", 1), self.assertRaises(ValueError):
            github_dense.decode(raw)

    def test_sync(self):
        with patch("tape.github.records", return_value=self.rows[:3]):
            for _ in range(2):
                github.sync(["Org/App"], self.path, self.root, cached=True, dense=True)
            raw = self.path.read_bytes()
            with self.assertRaises(ValueError):
                github.sync(
                    ["Org/App"], self.path, self.root, cached=True, indexed=True
                )
            self.assertEqual(raw, self.path.read_bytes())
