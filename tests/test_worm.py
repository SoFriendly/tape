import subprocess
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from tape.worm import changes, compare, scan


class WormTests(unittest.TestCase):
    def test_staged_matches_only(self):
        with TemporaryDirectory() as tmp:
            repo = Path(tmp)

            def git(*args):
                subprocess.run(["git", "-C", tmp, *args], check=True)

            git("init", "-q")
            file = repo / "two words.txt"
            file.write_text("first")
            git("add", "--", file.name)
            keys = list(changes(repo, "--cached").values())
            self.assertEqual(len(keys), 1)
            row = {
                "project": "Org/Code",
                "ref": "2",
                "head": "a" * 40,
                "kind": "pr",
                "state": "open",
                "draft": False,
                "snapshot": "2020-01-01T00:00:00Z",
                "worm_v1": keys,
            }
            history = SimpleNamespace(
                rows=[
                    row,
                    row | {"state": "closed"},
                    row | {"project": "org/else"},
                    row | {"worm_v1": None},
                ]
            )
            file.write_text("second")
            result = scan(history, "org/code", repo)
            self.assertEqual((result["indexed"], result["open"]), (1, 2))
            self.assertEqual(len(result["matches"]), 1)
            self.assertTrue(result["matches"][0]["stale"])
            hit = result["matches"][0]
            self.assertEqual((hit["staged_only"], hit["pr_only"]), (0, 0))
            partial = SimpleNamespace(rows=[row | {"worm_v1": [*keys, "extra"]}])
            local = {b"private": keys[0], b"other": "separate"}
            overlap = compare(partial, "org/code", local)["matches"][0]
            self.assertEqual(
                (overlap["matching_files"], overlap["staged_only"], overlap["pr_only"]),
                (1, 1, 1),
            )
            self.assertNotIn("private", str(overlap))
            self.assertFalse(
                compare(
                    history,
                    "org/code",
                    changes(repo, "--cached"),
                    datetime(2020, 1, 1, tzinfo=UTC),
                )["matches"][0]["stale"]
            )
            git("add", "--", file.name)
            (repo / "else.txt").write_text("first")
            git("add", "--", "else.txt")
            self.assertFalse(scan(history, "org/code", repo)["matches"])
