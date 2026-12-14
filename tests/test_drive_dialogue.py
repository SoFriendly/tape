"""Protect live conversation boundaries without changing private archives."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmarks.drive_conversations import check_turns, write_sessions
from benchmarks.drive_subscription import participant
from tape import drive_activity, transcripts
from tape.drive_dialogue import dialogue


class ConversationPrivacy(unittest.TestCase):
    def test_multi_provider_boundary(self):
        with participant() as node:
            user = Path.home()
            (node.home / "setup.json").write_text('{"full_history":true}')
            stream = node.create("demo", "disposable", "conversation", consent=True)
            write_sessions(node)
            result = transcripts.scan(user, {}, all_history=True)
            self.assertEqual(result, {"updated_turns": 13, "errors": 0})
            self.assertEqual(drive_activity.collect(node, stream), 7)
            self.assertEqual(drive_activity.collect(node, stream), 0)
            events = [row["event"] for row in node.activity(stream)]
            check_turns(events)
            self.assertIn("fixture.py", str(events))
            with transcripts.connect(transcripts.archive_path(user)) as db:
                originals = str(
                    [
                        transcripts.checked(row)["original"]
                        for row in db.execute("SELECT * FROM turns")
                    ]
                )
                for marker in (
                    "hiddenSystem",
                    "hiddenToolId",
                    "hiddenPayload",
                    "hiddenTruncated",
                    "hiddenInternal",
                    "hiddenReasoning",
                    "hiddenKey",
                    "hiddenSession",
                ):
                    self.assertIn(marker, originals)
            for mode in ("automatic", "curated"):
                other = node.create("demo", mode, mode, consent=True)
                with patch.object(drive_activity, "_turns", side_effect=AssertionError):
                    self.assertEqual(drive_activity.collect(node, other), 0)

    def test_nested_results_and_calls(self):
        call = {
            "name": "inspect",
            "arguments": {"path": "test.py"},
            "metadata": "hidden",
        }
        tests = {
            "hermes": {
                "content": "checking",
                "tool_calls": json.dumps([{"id": "hidden", "function": call}]),
            },
            "antigravity": {
                "type": "PLANNER_RESPONSE",
                "content": "checking",
                "tool_calls": [call],
            },
            "opencode": {
                "message": {"data": '{"role":"assistant"}'},
                "parts": [
                    {
                        "data": json.dumps(
                            {
                                "type": "tool",
                                "tool": "inspect",
                                "state": {
                                    "input": {"path": "test.py"},
                                    "output": "checking",
                                    "metadata": "hidden",
                                },
                            }
                        )
                    }
                ],
            },
            "claude": {
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "content": [
                                {"type": "text", "text": "checking test.py inspect"},
                                {"type": "thinking", "thinking": "hidden"},
                            ],
                        }
                    ]
                }
            },
            "codex": {
                "payload": {
                    "type": "function_call",
                    "name": "inspect",
                    "arguments": "checking test.py",
                    "call_id": "hidden",
                    "metadata": "hidden",
                }
            },
        }
        for agent, raw in tests.items():
            with self.subTest(agent=agent):
                text = dialogue({"agent": agent, "original": raw})
                self.assertIn("test.py", text)
                self.assertIn("checking", text)
                self.assertIn("inspect", text)
                self.assertNotIn("hidden", text)
        self.assertEqual(
            dialogue({"agent": "unknown", "original": {"text": "hidden"}}), ""
        )
