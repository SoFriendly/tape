import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape.artifact_context import ArtifactIndex, RecentArtifacts
from tape.bench_evidence import write
from tape.local_history import browse
from tape.session_reports import observations
from tape.studio import ingest


class Artifacts(TestCase):
    def setUp(self):
        card = {
            "id": "demo",
            "device": "Lamp",
            "controller": "Panel",
            "topic": "light",
            "sdk_commit": None,
            "sdk_link": "unknown",
            "feedback": "",
            "observation": "Burn in",
            "limits": "No binary",
            "sources": ["movie"],
        }
        self.data = {
            "aliases": {"device": {"Lamp": [], "Other": []}},
            "sources": {
                "movie": {"directory": "runs/blue", "sha256": "a" * 64},
                "red": {"file": "runs/red.mov", "sha256": "b" * 64},
            },
            "findings": [card, card | {"id": "second", "sources": ["red"]}],
        }
        self.index = ArtifactIndex(self.data)

    def test_exact_names(self):
        for text in [
            "blue",
            "runs/blue.jpg",
            "../runs/blue",
            "outside/runs/blue",
            "runs/blue/one",
            "runs/blue" + " " * 262145,
        ]:
            self.assertFalse(self.index.scan(text))
        self.assertEqual(
            self.index.scan('["runs/blue", "runs/red.mov"]'),
            (("demo", "movie"), ("second", "red")),
        )

    def test_window(self):
        def check(seconds=300, segment=1, mentions=None, text="runs/blue", hide=False):
            recent = RecentArtifacts(self.index)
            recent.observe(
                {
                    "state": {"segment": 1},
                    "source": {"timestamp": 10, "turn": 3},
                    "artifact_hits": self.index.scan(text),
                }
            )
            if hide:
                recent.annotate(None)
            source = {"turn": 7, "timestamp": 10 + seconds}
            recent.observe({"state": {"segment": segment}, "source": source})
            entry = {
                "speaker": "user",
                "source": source,
                "label": "feedback",
                "mentions": mentions or {},
            }
            recent.annotate(entry)
            return entry.get("artifact_context")

        self.assertEqual(check()["line"], 4)
        for opts in [
            {"seconds": 301},
            {"seconds": -1},
            {"segment": 2},
            {"mentions": {"device": ["Other"]}},
            {"mentions": {"revision": ["abcdeff"]}},
            {"text": "runs/red.mov runs/blue"},
            {"hide": True},
        ]:
            self.assertIsNone(check(**opts))

    def test_scoped_local_only(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            projects = {"lights": "/lab", "other": "/other"}
            (home / "projects.json").write_text(json.dumps(projects))
            path = home / "bench.cart"
            write(path, self.data)
            (home / "bench.json").write_text(
                json.dumps(
                    {
                        "workspaces": ["/lab"],
                        "sha256": sha256(path.read_bytes()).hexdigest(),
                    }
                )
            )

            def log(file, rows):
                file.parent.mkdir(parents=True)
                with file.open("w") as stream:
                    for row in rows:
                        print(
                            json.dumps({"timestamp": "2026-10-01T00:00:00Z"} | row),
                            file=stream,
                        )

            def codex(**kw):
                return {"type": "response_item", "payload": kw}

            call = codex(
                type="custom_tool_call", call_id="c", name="exec", input="inspect"
            )
            out = codex(
                type="custom_tool_call_output",
                call_id="c",
                output=[{"type": "input_text", "text": "private-output runs/blue"}],
            )
            msg = codex(
                type="message",
                role="user",
                content=[{"type": "input_text", "text": "It's worse."}],
            )
            c = home / ".codex/sessions/a.jsonl"
            log(
                c,
                [
                    {"type": "session_meta", "payload": {"cwd": "/lab"}},
                    out,
                    msg,
                    call,
                    out,
                    msg,
                    {"type": "turn_context", "payload": {"cwd": "/other"}},
                    {"type": "turn_context", "payload": {"cwd": "/lab"}},
                    msg,
                ],
            )
            a = home / ".claude/projects/b.jsonl"
            log(
                a,
                [
                    {
                        "type": "assistant",
                        "cwd": "/lab",
                        "message": {
                            "content": [
                                {
                                    "type": "tool_use",
                                    "name": "Bash",
                                    "id": "id",
                                    "input": {"command": "inspect"},
                                }
                            ]
                        },
                    },
                    {
                        "type": "user",
                        "cwd": "/lab",
                        "message": {
                            "content": [{"type": "tool_result", "tool_use_id": "id"}]
                        },
                        "toolUseResult": {"stdout": "private-output runs/blue"},
                    },
                    {
                        "type": "user",
                        "cwd": "/lab",
                        "message": {"content": "Looks better."},
                    },
                ],
            )
            self.assertFalse(any(ingest(home, projects, home)["added"].values()))
            self.assertNotIn("movie", (home / "cursor.json").read_text())
            self.assertEqual(list(observations(c, "codex", Path("/lab"))), [])
            result = browse(home, "lights", "demo", dialogue=True, user=home)
            self.assertEqual(
                sorted(
                    (r["source"]["agent"], r["artifact_context"]["line"])
                    for r in result["rows"]
                ),
                [("claude", 2), ("codex", 5)],
            )
            for forbidden in ["private-output", "runs/blue", "cited_by"]:
                self.assertNotIn(forbidden, json.dumps(result))
            self.assertEqual(
                browse(home, "lights", cited=True, dialogue=True, user=home)["total"], 0
            )
            self.assertEqual(browse(home, "lights", "demo", user=home)["total"], 0)
