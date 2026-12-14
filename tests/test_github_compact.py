from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import github, github_compact
from tape.memory import Memory


class CompactTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "source.cart"
        self.out = self.root / "compact.cart"
        self.rows = [
            {
                "project": "a/b",
                "ref": str(i + 1),
                "kind": "issue",
                "title": "snow ☃",
                "body": "a\nb\x00" * (2000 if i == 2 else 2),
                "snapshot": "2026-01-01T00:00:00Z",
                "state": "open",
            }
            for i in range(9)
        ]
        with Memory(self.path) as db:
            github.write(db, self.rows)

    def test_pack_and_read(self):
        original = self.path.read_bytes()
        result = github.pack(self.path, self.out)
        self.assertEqual(result["verified"], 9)
        decoded = github_compact.Snapshot(self.out)
        self.assertEqual(list(decoded), self.rows)
        for i in reversed(range(9)):
            self.assertEqual(decoded[i], self.rows[i])
        for bad in (-1, 9, True):
            with self.assertRaises(IndexError):
                _ = decoded[bad]
        h = github.History.load(self.out, reference=("a/b", "3"))
        self.addCleanup(h.db.close)
        self.assertEqual(h.rows, [self.rows[2]])
        for dest in (self.path, self.out):
            with self.assertRaises(FileExistsError):
                github.pack(self.path, dest)
        self.assertEqual(self.path.read_bytes(), original)

    def test_corruption(self):
        github.pack(self.path, self.out)
        raw = self.out.read_bytes()
        for index in (0, 8, 12, 16, 70, -10, -1):
            changed = bytearray(raw)
            changed[index] ^= 1
            self.out.write_bytes(changed)
            with self.assertRaises(ValueError):
                list(github_compact.Snapshot(self.out))
        for data in (raw[:10], raw[:-1], raw + b"x"):
            self.out.write_bytes(data)
            with self.assertRaises(ValueError):
                github.History.load(self.out)

    def test_sync_refresh(self):
        rows = [dict(r, updated=r["snapshot"]) for r in self.rows]
        with patch("tape.github.records", return_value=rows):
            for compact in (False, False, True):
                path = self.out if compact else self.path
                self.assertEqual(
                    github.sync(["a/b"], path, self.root, cached=True, compact=compact)[
                        "verified"
                    ],
                    9,
                )
            with self.assertRaises(ValueError):
                github.sync(["a/b"], self.out, self.root, cached=True)
        self.assertEqual(list(github_compact.Snapshot(self.out)), rows)

    def test_dictionary_and_group_integrity(self):
        data = [
            dict(self.rows[0], ref=str(i), body=("prefix" + str(i) + "\n") * 200)
            for i in range(300)
        ]
        github_compact.write_new(self.out, data)
        raw = self.out.read_bytes()
        _, _, length = github_compact.HEADER.unpack_from(raw)
        self.assertGreater(length, 0)
        self.assertEqual(list(github_compact.Snapshot(self.out)), data)
        bad = bytearray(raw)
        bad[github_compact.HEADER.size] ^= 1
        self.out.write_bytes(bad)
        with self.assertRaisesRegex(ValueError, "directory"):
            github_compact.Snapshot(self.out)

    def test_exact_index_selective(self):
        github.pack(self.path, self.out, indexed=True)
        self.assertEqual(github_compact.version(self.out), 3)
        snap = github_compact.Snapshot(self.out)
        with patch.object(snap, "_block", wraps=snap._block) as block:
            self.assertFalse(snap.lookup("a/b", "70"))
            block.assert_not_called()
            self.assertEqual(snap.lookup("A/B", "9"), self.rows[8:])
            block.assert_called_once_with(2)
        self.assertEqual(list(snap), self.rows)
        changed = bytearray(self.out.read_bytes())
        changed[github_compact.HEADER.size + github_compact.COUNT.size] ^= 1
        self.out.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, "directory"):
            github_compact.Snapshot(self.out)

    def test_collisions_and_ambiguity(self):
        row = self.rows[0]
        rows = [
            row,
            dict(row, project="other/app"),
            dict(row, kind="commit"),
            dict(row, ref="10"),
            dict(row, title="duplicate"),
        ]
        with patch.object(github_compact, "_key", return_value=b"x" * 8):
            github_compact.write_new(self.out, rows, indexed=True)
            snap = github_compact.Snapshot(self.out)
            snap.validate_index(rows)
            self.assertEqual(snap.lookup("a/b", "1"), [row, rows[-1]])
            self.assertFalse(snap.lookup("a/b", "2"))
            self.assertEqual(snap.lookup("other/app", "1"), [rows[1]])
            h = github.History.load(self.out, reference=("a/b", "1"))
            self.addCleanup(h.db.close)
            self.assertEqual(h.references.resolve("Check a/b#1"), ("unknown", []))

    def test_selective_limits(self):
        github.pack(self.path, self.out, indexed=True)
        data = self.out.read_bytes()
        with self.assertRaises(TypeError):
            github_compact.Snapshot.from_bytes(bytearray(data), selective=True)
        for raw in [data[:-1], data + b"x"]:
            with self.assertRaises(ValueError):
                github_compact.Snapshot.from_bytes(raw, selective=True)
        with (
            patch.object(github_compact, "MAX_FRAME", 1024),
            self.assertRaisesRegex(ValueError, "expansion"),
        ):
            github.History.from_cached(data, reference=("a/b", "1"))
        with (
            patch.object(github_compact, "MAX_RAW", 1),
            self.assertRaisesRegex(ValueError, "expansion"),
        ):
            github.History.from_cached(data, reference=("a/b", "9"))
        bad = data[:-1] + bytes([data[-1] ^ 1])
        with self.assertRaises(ValueError):
            github.History.from_cached(bad, reference=("a/b", "9"))
        fast = github_compact.Snapshot.from_bytes(data, selective=True)
        self.assertEqual(list(fast), self.rows)
        self.assertEqual(list(fast), self.rows)
