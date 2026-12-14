import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import ci


class TestCI(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "context.cart"
        self.xml = self.root / "results.xml"
        self.row = {
            "format": "tape-ci-v1",
            "project": "org/repo",
            "revision": "a" * 40,
            "topic": "display",
            "suite": "bus",
            "run": "1",
            "candidate": None,
            "passed": 1,
            "failed": 0,
            "skipped": 0,
        }

    @patch.object(ci, "target", return_value=("a" * 40, False, {}))
    def test_prior(self, target):
        patchfile = self.root / "fix.patch"
        patchfile.write_bytes(b"identical bytes\n")
        key = ci.digest(patchfile.read_bytes())
        first = dict(self.row, candidate=key, failed=1, passed=0)
        rows = [
            first,
            dict(first, run="2", candidate=ci.digest(b"other")),
            dict(first, run="3", revision="b" * 40),
            dict(first, topic="other"),
            dict(first, suite="other"),
            dict(self.row, candidate=key, run="4"),
        ]
        sha = ci.build(rows, self.path)
        argv = [
            "tape",
            "ci",
            "prior",
            "--project",
            "org/repo",
            "--topic",
            "display",
            "--suite",
            "bus",
            "--archive",
            str(self.path),
            "--sha256",
            sha,
            "--candidate",
            str(patchfile),
        ]
        with patch.object(sys, "argv", argv), patch("builtins.print") as output:
            ci.main()
        actual = json.loads(output.call_args.args[0])
        self.assertTrue(actual["conflicting"])
        self.assertEqual(
            [(item["turn"], item["status"]) for item in actual["history"]],
            [(0, "failed"), (5, "passed")],
        )
        self.assertNotIn("identical bytes", output.call_args.args[0])
        with self.assertRaises(ValueError):
            ci.prior_candidate(rows, self.root, "display", "bus", key[:12])
        target.return_value = ("a" * 40, True, {})
        self.assertFalse(
            ci.prior_candidate(rows, self.root, "display", "bus", key)["history"]
        )

    def test_junit(self):
        self.xml.write_text("""<testsuites><testsuite tests="4">
        <testcase/><testcase><skipped/></testcase>
        <testcase><failure/></testcase><testcase><error/></testcase>
        </testsuite></testsuites>""")
        self.assertEqual(ci.junit(self.xml), {"passed": 1, "failed": 2, "skipped": 1})
        for bad in [
            "<testsuite/>",
            "<!DOCTYPE x><testsuite><testcase/></testsuite>",
            '<testsuite failures="1"><testcase/></testsuite>',
            '<testsuite><testcase><x:failure xmlns:x="other"/></testcase></testsuite>',
        ]:
            self.xml.write_text(bad)
            with self.assertRaises(ValueError):
                ci.junit(self.xml)

    def test_roundtrip(self):
        sha = ci.build([self.row], self.path)
        with self.assertRaises(FileExistsError):
            ci.build([self.row], self.path)
        with self.assertRaises(ValueError):
            ci.load(self.path, sha, "org/other")
        copy = self.root / "copy"
        self.assertEqual(
            ci.load(self.path, sha, "org/repo", destination=copy), [self.row]
        )
        copy.write_bytes(copy.read_bytes() + b"x")
        with patch.object(ci, "Memory") as memory, self.assertRaises(ValueError):
            ci.load(copy, sha, "org/repo")
        memory.assert_not_called()

    def test_schema(self):
        for row in [
            self.row,
            dict(self.row, log="private"),
            dict(self.row, failed=-1),
            dict(self.row, topic="../secret"),
            dict(self.row, passed=True),
        ]:
            with self.assertRaises(ValueError):
                ci.build([self.row, row], self.path)
            self.assertFalse(self.path.exists())

    @patch.object(ci, "checkout", return_value=("a" * 40, False))
    def test_cli_append(self, checkout):
        patchfile = self.root / "fix"
        patchfile.write_text("private code")
        self.xml.write_text(
            '<testsuite><testcase name="private"><system-out>private</system-out></testcase></testsuite>'
        )
        args = [
            "tape",
            "ci",
            "build",
            "--repo",
            str(self.root),
            "--topic",
            "display",
            "--suite",
            "bus",
            "--project",
            "org/repo",
            "--junit",
            str(self.xml),
            "--candidate",
            str(patchfile),
        ]
        with (
            patch.object(
                sys, "argv", args + ["--run", "1", "--output", str(self.path)]
            ),
            patch("builtins.print") as output,
        ):
            ci.main()
        second = self.root / "second"
        with (
            patch.object(
                sys,
                "argv",
                args
                + [
                    "--run",
                    "2",
                    "--previous",
                    str(self.path),
                    "--previous-sha256",
                    output.call_args.args[0],
                    "--output",
                    str(second),
                ],
            ),
            patch("builtins.print") as output2,
        ):
            ci.main()
        rows = ci.load(second, output2.call_args.args[0], "org/repo")
        self.assertEqual([r["run"] for r in rows], ["1", "2"])
        self.assertNotIn("private", json.dumps(rows))
        self.assertEqual(rows[1]["candidate"], ci.digest(patchfile.read_bytes()))

    @patch.object(ci, "checkout", return_value=("b" * 40, False))
    def test_gitlink(self, checkout):
        rows = [
            self.row,
            dict(self.row, run="2", failed=1),
            dict(self.row, run="3", revision="c" * 40),
        ]
        args = (rows, self.root, "display", "bus")
        self.assertIsNone(ci.last_pass(*args)["last_pass"])
        with patch.object(
            ci, "git", return_value="160000 commit " + "a" * 40 + "\tsdk"
        ):
            hit = ci.last_pass(*args, dependency="sdk")
            self.assertEqual(hit["last_pass"]["run"], "1")
            self.assertEqual(hit["latest"], "failed")
            checkout.return_value = ("b" * 40, True)
            self.assertIsNone(ci.last_pass(*args, dependency="sdk")["last_pass"])
            self.assertEqual(
                ci.recall(*args, dependency="sdk")["history"][0]["freshness"], "dirty"
            )
            with self.assertRaises(ValueError):
                ci.last_pass(*args, dependency="../sdk")
        self.assertEqual(ci.status(dict(self.row, passed=0, skipped=1)), "skipped")

    def test_description_validation(self):
        row = dict(self.row, format="tape-ci-v2", description="Clock GPIO timing")
        sha = ci.build([row], self.path)
        rows = ci.load(self.path, sha, "org/repo")
        self.assertEqual(rows[0]["description"], row["description"])
        for bad in ["", "a" * 241, "line\nline", 3]:
            with self.assertRaises(ValueError):
                ci.validate(dict(row, description=bad), "org/repo")

    def test_catalog_cli(self):
        earlier = dict(self.row, format="tape-ci-v2", description="Old")
        current = dict(earlier, run="2", description="New")
        other = dict(self.row, topic="other", run="3")
        rows = [earlier, current, other, dict(self.row, run="4")]
        sha = ci.build(rows, self.path)
        args = [
            "tape",
            "ci",
            "topics",
            "--archive",
            str(self.path),
            "--sha256",
            sha,
            "--project",
            "org/repo",
        ]
        with patch.object(sys, "argv", args), patch("builtins.print") as out:
            ci.main()
        result = json.loads(out.call_args.args[0])
        self.assertEqual(
            result,
            {
                "project": "org/repo",
                "topics": [
                    {"topic": "display", "suite": "bus", "description": "New"},
                    {"topic": "other", "suite": "bus", "description": ""},
                ],
            },
        )
        self.assertEqual(
            ci.topics(rows)["topics"], [("display", "bus"), ("other", "bus")]
        )
        with (
            patch.object(sys, "argv", ["tape", "find", "question"]),
            patch("sys.stderr"),
            self.assertRaises(SystemExit),
        ):
            ci.main()
