from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import github_delta as delta
from tape.github_dense import write_new


class GitHubDelta(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.old, self.new, self.patch, self.out = [
            root / k for k in ("old", "new", "delta", "output")
        ]
        self.rows = [
            {
                "kind": "issue",
                "project": "team/repo",
                "ref": str(i),
                "title": "abc",
                "snapshot": "one",
            }
            for i in range(6)
        ]
        write_new(self.old, self.rows)
        target = [self.rows[i] | {"snapshot": "two"} for i in (3, 4, 5, 0)]
        target.extend(
            [
                self.rows[2] | {"snapshot": "two", "title": "changed"},
                self.rows[0] | {"ref": "7", "snapshot": "two"},
            ]
        )
        write_new(self.new, target)
        self.digest = sha256(self.new.read_bytes()).hexdigest()

    def test_exact_reorder_deletion_addition(self):
        info = delta.create(self.old, self.new, self.patch)
        self.assertEqual((info["reused"], info["literal"], info["edited"]), (4, 1, 1))
        result = delta.apply(self.old, self.patch, self.out, self.digest)
        self.assertEqual(result["verified"], 6)
        self.assertEqual(self.new.read_bytes(), self.out.read_bytes())
        with self.assertRaises(FileExistsError):
            delta.apply(self.old, self.patch, self.out, self.digest)
        with self.assertRaises(FileExistsError):
            delta.create(self.old, self.new, self.old)

    def test_fail_closed(self):
        delta.create(self.old, self.new, self.patch)
        raw = self.patch.read_bytes()
        for old, digest, data in [
            (self.new, self.digest, raw),
            (self.old, "a" * 64, raw),
            (self.old, self.digest, raw[:-1]),
            (self.old, self.digest, raw + b"x"),
            (self.old, "b" * 64, raw[:40] + b"\xbb" * 32 + raw[72:]),
        ]:
            self.patch.write_bytes(data)
            with self.assertRaises(ValueError):
                delta.apply(old, self.patch, self.out, digest)
            self.assertFalse(self.out.exists())

    def test_expansion_bounds(self):
        for op in ([-1, 1], [0, 0], [0, 7], [False, 2], [2, "3"], "raw"):
            with self.assertRaises(ValueError):
                delta._expand(self.rows, ["x", [op]])
        with patch.object(delta, "MAX_ROWS", 6), self.assertRaises(ValueError):
            delta._expand(self.rows, ["x", [[0, 6], [1, 1]]])
        with patch.object(delta, "MAX_RAW", 1), self.assertRaises(ValueError):
            delta._expand(self.rows, ["x", [[0, 1]]])

    def test_parent_upgrade(self):
        base = [
            dict(r, kind="commit", ref=str(i) * 40) for i, r in enumerate(self.rows)
        ]
        target = [
            {
                **dict(list(r.items())[:3]),
                "parents": [base[1]["ref"], "new"],
                **dict(list(r.items())[3:]),
            }
            for r in base
        ]
        ops, _ = delta._encode(base, target)
        self.assertEqual(ops[1][0], ["parents", 0, {"parents": [1, "new"]}, 3])
        rebuilt = delta._expand(base, ops)
        self.assertEqual(
            [list(r.items()) for r in rebuilt], [list(r.items()) for r in target]
        )
        with self.assertRaises(TypeError):
            delta._expand(base, ["now", [["parents", 0, {"parents": [-1]}, 3]]])
        base[1]["project"] = "other/repo"
        with self.assertRaises(ValueError):
            delta._expand(base, ops)
