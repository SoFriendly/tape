import json
import unittest
from unittest.mock import patch

from tape.github import History
from tape.inclusion import ancestors, gitlink, parents
from tape.team import quiet

A, B, C, D, E = [c * 40 for c in "abcde"]
SDK = "org/sdk"


def sample(kind, ref, **extra):
    return {
        "project": SDK,
        "ref": ref,
        "kind": kind,
        "state": "merged" if kind == "pr" else "branch_or_tag",
        "sha": ref,
        "title": "private text",
        "body": "",
        "closed": None,
        "reason": None,
        "draft": False,
        "base": None,
        "snapshot": "2026-12-14T04:56:35Z",
        **extra,
    }


class Inclusion(unittest.TestCase):
    def test_complete_graph_required(self):
        graph = {A: [], B: [A], C: [A], D: [B, C]}
        self.assertEqual(ancestors(graph, D), {A, B, C, D})
        self.assertIsNone(ancestors(graph, E))
        self.assertIsNone(ancestors(graph | {C: [E]}, D))
        self.assertIsNone(ancestors(graph | {C: [D]}, D))
        self.assertFalse(parents([sample("commit", A)], SDK))
        self.assertFalse(parents([sample("commit", A, parents=[])] * 2, SDK))

    def test_merged_dependency(self):
        h = History(
            [
                sample("pr", "12", sha=C),
                sample("commit", A, parents=[]),
                sample("commit", B, parents=[A]),
                sample("commit", C, parents=[A]),
                sample("commit", D, parents=[B, C]),
                sample("commit", E, project="org/app", parents=[C]),
            ]
        )
        self.addCleanup(h.db.close)
        for pin, expected in [(B, False), (D, True), (E, None)]:
            with patch("tape.inclusion.gitlink", return_value=(A, pin)):
                task = "Review org/sdk#12"
                result = h.check(
                    task, default_project=SDK, dependency=(".", "deps/sdk")
                )
                result["stale"] = False
                self.assertIs(result["ancestry"]["included"], expected)
                note = quiet(result, task)
                self.assertNotIn("private text", note)
                self.assertEqual(json.loads(note)["ancestry"], result["ancestry"])
                self.assertNotIn(
                    "ancestry",
                    h.check(task, default_project="org/app", dependency=(".", "app")),
                )
                self.assertNotIn("ancestry", h.check(task, default_project=SDK))
                self.assertNotIn(
                    "ancestry",
                    h.check(
                        "Review #12 and #13",
                        default_project=SDK,
                        dependency=(".", "sdk"),
                    ),
                )

    def test_gitlink_exact_path(self):
        with patch(
            "tape.inclusion.subprocess.check_output",
            side_effect=[A.encode(), f"160000 commit {C}\tdeps/sdk\n".encode()],
        ):
            self.assertEqual(gitlink(".", "deps/sdk"), (A, C))
        for name in ["../sdk", "-bad", "/sdk", "sdk:branch"]:
            with self.assertRaises(ValueError):
                gitlink(".", name)
        with (
            patch(
                "tape.inclusion.subprocess.check_output",
                side_effect=[A.encode(), f"100644 blob {C}\tdeps/sdk\n".encode()],
            ),
            self.assertRaises(ValueError),
        ):
            gitlink(".", "deps/sdk")
