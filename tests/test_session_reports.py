import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import Personal
from tape.session_reports import capture, collect, report


class TestReports(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "test.jsonl"
        self.project = Path("/project")
        self.personal = Personal(self.root, "reports")
        self.timestamp = "2026-12-01T00:00:00Z"

    def write(self, rows):
        self.path.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def test_summaries(self):
        self.assertEqual(
            report("pytest -q", "2 failed, 4 passed in 0.10s")[1],
            {"result": "failed", "passed": 4},
        )
        self.assertEqual(report("unittest", "Ran 5 tests in 2.0s\n\nOK")[1]["tests"], 5)
        self.assertIsNone(report("pytest", "2 passed in 1s\n3 failed in 2s"))
        self.assertIsNone(report("cat note", "2 passed in 2s"))
        self.assertIsNone(report("pytest", "1 skipped in 2s"))

    def test_codex(self):
        def call(kind, **kw):
            return {
                "type": "response_item",
                "timestamp": self.timestamp,
                "payload": {"type": kind, "call_id": "a", **kw},
            }

        rows = [
            {"type": "session_meta", "payload": {"cwd": "/project"}},
            call("custom_tool_call", name="exec", input="pio run --private"),
            call(
                "custom_tool_call_output",
                output=[
                    {
                        "type": "input_text",
                        "text": "private\\n==== [FAILED] Took 20.2 seconds ====",
                    }
                ],
            ),
        ]
        self.write(rows)
        results = collect([self.path], "codex", self.project)
        self.assertEqual(capture(self.personal, results), 1)
        self.assertEqual(capture(self.personal, results), 0)
        self.assertNotIn("private", json.dumps(results))
        hit = self.personal.evidence("What was the last platformio result?")
        self.assertEqual(hit["source"]["turn"], 2)
        self.assertEqual(hit["value"], "failed")
        self.assertFalse(self.personal.context("What was the platformio result on X4?"))
        self.assertFalse(self.personal.context("What was the first platformio result?"))
        self.assertFalse(collect([self.path], "codex", Path("/elsewhere")))
        rows[0]["payload"]["source"] = {"subagent": {}}
        self.write(rows)
        self.assertFalse(collect([self.path], "codex", self.project))

    def test_claude(self):
        rows = [
            {
                "cwd": "/project",
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "id": "a",
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "python -m unittest"},
                        }
                    ]
                },
            },
            {
                "timestamp": self.timestamp,
                "type": "user",
                "message": {"content": [{"type": "tool_result", "tool_use_id": "a"}]},
                "toolUseResult": {"stderr": "Ran 7 tests in 0.3s\nFAILED (errors=1)"},
            },
        ]
        self.write(rows)
        got = collect([self.path], "claude", self.project)
        self.assertEqual(got[0]["state"], {"tests": 7, "result": "failed"})
        rows[1]["toolUseResult"]["interrupted"] = True
        self.write(rows)
        self.assertFalse(collect([self.path], "claude", self.project))
