import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.image_context import ImageTrail
from tape.local_history import browse
from tape.review_quotes import paired_statements
from tape.session_reports import observations
from tape.studio import ingest


def item(**payload):
    return {"type": "response_item", "payload": payload}


def user(text):
    return item(
        type="message", role="user", content=[{"type": "input_text", "text": text}]
    )


call = item(type="custom_tool_call", call_id="a", name="exec", input="run")
result = item(
    type="custom_tool_call_output",
    call_id="a",
    output=[
        {"type": "input_image", "image_url": "data:image/png;base64," + x}
        for x in ("YQ==", "YQ==", "Yg==")
    ]
    + [{"type": "input_image", "image_url": "https://untrusted.invalid/image"}],
)
start = {"type": "session_meta", "payload": {"cwd": "/book"}}


class VisualFeedback(TestCase):
    def test_context_is_local_and_correction_visible_from_either_side(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            path = home / ".codex/sessions/demo.jsonl"
            path.parent.mkdir(parents=True)
            projects = {"story": "/book"}
            (home / "projects.json").write_text(json.dumps(projects))
            rows = [
                start,
                result,
                user("Looks better."),
                call,
                result,
                user("Its a problem with chapter two as well"),
                item(
                    type="message",
                    role="assistant",
                    phase="final_answer",
                    content=[{"type": "output_text", "text": "hidden " * 200}],
                ),
                user("Ok confirmed it’s not a problem with chapter two."),
                user("my password is hidden"),
                user("Looks fine."),
                call,
                result,
                {"type": "turn_context", "payload": {"cwd": "/other"}},
                {"type": "turn_context", "payload": {"cwd": "/book"}},
                user("Looks good."),
            ]
            path.write_text(
                "".join(
                    json.dumps(r | {"timestamp": f"2026-11-01T00:00:{i:02d}Z"}) + "\n"
                    for i, r in enumerate(rows)
                )
            )
            self.assertEqual(ingest(home, projects, home)["errors"], 0)
            self.assertNotIn("image_context", (home / "cursor.json").read_text())
            self.assertFalse(list(observations(path, "codex", Path("/book"))))
            with self.assertRaises(ValueError):
                list(observations(path, "codex", Path("/book"), image_context=True))
            with patch("tape.bench_evidence.load", side_effect=AssertionError):
                hits = browse(home, "story", dialogue=True, visual=True, user=home)
            self.assertEqual(hits["total"], 2)
            for r in hits["rows"]:
                self.assertEqual(r["image_context"]["distinct"], 2)
                self.assertEqual(r["image_context"]["lines"], [5])
                self.assertEqual(r["image_context"]["count"], 3)
                self.assertEqual(
                    {
                        r["opposite_statements"][0]["source"]["turn"],
                        r["source"]["turn"],
                    },
                    {5, 7},
                )
            for x in ("hidden", "YQ==", "Yg==", "image_url", "untrusted"):
                self.assertNotIn(x, json.dumps(hits["rows"]))
            self.assertNotIn(
                "image_context", json.dumps(browse(home, "story", user=home))
            )
            with self.assertRaises(ValueError):
                browse(home, "story", visual=True, user=home)
            with self.assertRaises(ValueError):
                browse(home, "story", dialogue=True, visual=1, user=home)

    def test_claude_pair_and_expiry(self):
        trail = ImageTrail()
        request = {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "name": "Read", "id": "x"}]},
        }
        reply = {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "x",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/jpeg",
                                    "data": "YQ==",
                                },
                            }
                        ],
                    }
                ]
            },
        }
        trail.observe(request | {"isSidechain": True}, "claude", 1, 1)
        trail.observe(reply, "claude", 2, 2)
        self.assertIsNone(trail.context())
        trail.observe(request, "claude", 3, 3)
        trail.observe(reply, "claude", 4, 4)
        trail.observe(reply, "claude", 5, 304)
        self.assertEqual(
            trail.context(),
            {"lines": [4], "outputs": 1, "seconds": 300, "count": 1, "distinct": 1},
        )
        trail.observe(reply, "claude", 6, 305)
        self.assertIsNone(trail.context())
        trail.observe(request, "claude", 7, 306)
        trail.observe(reply, "claude", 8, 305)
        self.assertIsNone(trail.context())

    def test_avoid_unrelated_reversals(self):
        def row(text, t, block=0):
            return block, {"quote": text, "source": {"turn": t, "timestamp": t}}

        first = row("The gate is still locked", 1)
        second = row("The gate isn't still locked", 3)
        self.assertEqual(len(paired_statements([first, second])), 2)
        self.assertFalse(paired_statements([first, (0, None), second]))
        self.assertFalse(
            paired_statements([first, row("The gate is not still locked", 3, 1)])
        )
        self.assertFalse(
            paired_statements([first, row("The gate is not still locked", 902)])
        )
        for text in (
            "The bridge isn't still locked",
            "The gate isn't still locked?",
            "Maybe the gate isn't still locked",
            "The gate is still locked",
        ):
            self.assertFalse(paired_statements([first, row(text, 3)]))
