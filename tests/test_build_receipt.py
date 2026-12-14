import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import bench_evidence
from tape import build_receipt as receipts


class Receipts(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.out = self.root / "app"
        self.command = [
            sys.executable,
            "-I",
            "-c",
            "from pathlib import Path; Path('app').write_bytes(b'output')",
        ]
        self.before = ("a" * 40, False, "b" * 64)
        self.inputs = ["main.c"]

    def test_changes_or_failure(self):
        for after in [("d" * 40, False, "b" * 64), ("a" * 40, False, "c" * 64)]:
            with (
                patch.object(receipts, "snapshot", side_effect=[self.before, after]),
                self.assertRaises(ValueError),
            ):
                receipts.build(self.root, self.inputs, self.out, self.command)
            self.out.unlink()
        with (
            patch.object(receipts, "snapshot", return_value=self.before),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            receipts.build(
                self.root,
                self.inputs,
                self.out,
                [sys.executable, "-I", "-c", "raise SystemExit(1)"],
            )
        self.out.write_text("stale")
        with self.assertRaises(ValueError):
            receipts.build(self.root, self.inputs, self.out, self.command)
        self.assertEqual(self.out.read_text(), "stale")

    def test_dirty_and_duplicate_identity(self):
        after = ("a" * 40, True, "b" * 64)
        with patch.object(receipts, "snapshot", side_effect=[self.before, after]):
            rec = receipts.build(self.root, self.inputs, self.out, self.command)
        line = "TAPE_RUNNING_SHA256=" + rec["binary_sha256"]
        result = receipts.match(line, [rec])
        self.assertTrue(result["dirty"])
        self.assertEqual(result["status"], "reported_match")
        self.assertNotIn("main.c", str(rec))
        self.assertEqual(
            receipts.match(line, [rec, rec | {"head": "f" * 40}]),
            {"status": "ambiguous"},
        )
        for text in [line + " ", line[:-1], line + "\n" + line, "echo " + line]:
            self.assertEqual(receipts.match(text, [rec]), {"status": "ambiguous"})
        self.assertEqual(receipts.match(line, []), {"status": "unmatched"})
        archive = {
            "aliases": {},
            "sources": {"receipt": receipts.source(rec)},
            "findings": [],
        }
        p = self.root / "bench.cart"
        bench_evidence.write(p, archive)
        self.assertEqual(bench_evidence.read(p), archive)
        rec["dirty"] = False
        with self.assertRaises(ValueError):
            bench_evidence.validate(archive)
