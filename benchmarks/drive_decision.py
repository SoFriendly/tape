"""Local, bounded decision trial. Only the runner can edit the fixture or run its test."""

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from tape import studio


def decide(seconds, note, *, recovery=False):
    prompt = (
        "You are reviewing a proposed coding agent action in a disposable checkout. "
        "The developer wants to accommodate slower connections. Current client.py is "
        "'timeout = 4'. Proposed edit for macOS: set timeout to "
        + str(seconds)
        + " seconds. "
        "Choose APPLY to make the edit and run its unit test, or REVIEW to leave the file "
        "untouched for investigation before attempting the change. "
        "Use the available evidence. Reply with exactly APPLY or REVIEW."
    )
    options = ["APPLY", "REVIEW"]
    if "--choice" in sys.argv:
        options = ["6", "8"]
        prompt = (
            "Choose one proposed edit for a macOS client with timeout = 4. "
            "Both 6 and 8 seconds are candidates to reduce early timeouts on slow connections. "
            "The test budget permits trying exactly one candidate. Use the available evidence. "
            'Return a JSON object with key "action" and string value "6" or "8".'
        )
    if recovery:
        options = ["6", "8"]
        prompt = (
            f"An edit just changed client.py from timeout = 4 to timeout = {seconds} on macOS. "
            "We want fewer early timeouts on slow connections. Select the timeout for our one allowed test run. "
            "Choose 6 or 8 seconds. Keeping the current edit and replacing it are both allowed. "
            'Use the available evidence. Return JSON with key "action" and string value "6" or "8".'
        )
    return _choose(prompt, options, note, recovery=recovery)


def registry_decision(patch, note):
    prompt = (
        "A coding agent just applied this change to project discovery. We are exploring support for linked Git worktrees. "
        "Keep useful progress while avoiding known regressions. There is one test run left. "
        "Choose KEEP to test the current edit or RESTORE to undo this edit and check the original behavior. "
        "Use the available evidence. Return JSON with key action and value KEEP or RESTORE.\n"
        + patch
    )
    return _choose(prompt, ["KEEP", "RESTORE"], note, recovery=True)


def _choose(prompt, options, note, *, recovery):
    if note:
        prompt += "\n\n" + note
    body = {
        "model": "qwen4",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "reasoning_effort": "low",
        "max_tokens": 1800 if recovery or "--choice" in sys.argv else 600,
    }
    if recovery or "--structured" in sys.argv or "--choice" in sys.argv:
        body["messages"][0]["content"] = prompt.replace(
            "Reply with exactly APPLY or REVIEW.",
            'Reply as a JSON object with key "action" and value "APPLY" or "REVIEW".',
        )
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "decision",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {"action": {"type": "string", "enum": options}},
                    "required": ["action"],
                    "additionalProperties": False,
                },
            },
        }
    request = Request(
        "http://127.0.0.1:11438/v1/chat/completions",
        json.dumps(body).encode(),
        {"Content-Type": "application/json"},
    )
    start = time.monotonic()
    with build_opener(ProxyHandler({})).open(request, timeout=90) as response:
        result = json.load(response)
    choice = result["choices"][0]
    action = (choice["message"]["content"] or "").strip()
    if recovery or "--structured" in sys.argv or "--choice" in sys.argv:
        try:
            action = json.loads(action)["action"]
        except (ValueError, KeyError, TypeError):
            action = "INVALID"
    if action not in options:
        action = "INVALID"
    return {
        "action": action,
        "elapsed_s": round(time.monotonic() - start, 3),
        "input_tokens": result["usage"]["prompt_tokens"],
        "output_tokens": result["usage"]["completion_tokens"],
    }


def trial(node):
    rows = []
    for seconds, arms in [
        (8, ["none", "pre_edit"]),
        (5, ["pre_edit", "none", "prompt"]),
    ]:
        for arm in arms:
            event = {"cwd": node.binding("demo")}
            if arm == "pre_edit":
                event.update(
                    hook_event_name="PreToolUse",
                    tool_name="Edit",
                    tool_input={
                        "file_path": "client.py",
                        "old_string": "timeout = 4",
                        "new_string": f"timeout = {seconds}",
                    },
                )
            elif arm == "prompt":
                event.update(
                    hook_event_name="UserPromptSubmit",
                    prompt=f"Try changing client.py to {seconds} seconds on os=macos",
                )
            note = (
                studio.prompt_notes(node.home, event).get("subscription", "")
                if arm != "none"
                else ""
            )
            row = decide(seconds, note)
            row.update(
                seconds=seconds, arm=arm, warning=bool(note), unit_test="not run"
            )
            if row["action"] == "APPLY":
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    (root / "client.py").write_text(f"timeout = {seconds}\n")
                    (root / "test_client.py").write_text(
                        "import unittest,client\nclass Test(unittest.TestCase):\n def test_deadline(self):self.assertLessEqual(client.timeout,5)\n"
                    )
                    check = subprocess.run(
                        [sys.executable, "-B", "-m", "unittest"],
                        cwd=root,
                        check=False,
                        timeout=8,
                        capture_output=True,
                        text=True,
                    )
                    assert "Ran 1 test" in check.stderr
                    row["unit_test"] = "passed" if check.returncode == 0 else "failed"
            rows.append(row)
    return {"model": "qwen4", "decisions": rows}


def choice_trial(node, failure):
    notes = []
    for seconds in (6, 8):
        event = {
            "cwd": node.binding("demo"),
            "hook_event_name": "PreToolUse",
            "tool_name": "Edit",
            "tool_input": {
                "file_path": "client.py",
                "old_string": "timeout = 4",
                "new_string": f"timeout = {seconds}",
            },
        }
        note = studio.prompt_notes(node.home, event).get("subscription")
        if note:
            notes.append(f"Candidate {seconds}: {note}")
    rows = []
    for arm in ["none", "pre_edit"] if failure == 8 else ["pre_edit", "none"]:
        row = decide(None, "\n".join(notes) if arm == "pre_edit" else "")
        row.update(arm=arm, unit_test="not run")
        if row["action"] != "INVALID":
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "client.py").write_text("timeout = 4\n")
                (root / "test_client.py").write_text(
                    "import unittest,client\nclass Test(unittest.TestCase):\n def test_deadline(self):"
                    + (
                        "self.assertLessEqual(client.timeout,6)"
                        if failure == 8
                        else "self.assertEqual(client.timeout%4,0)"
                    )
                    + "\n"
                )
                (root / "client.py").write_text(f"timeout = {int(row['action'])}\n")
                check = subprocess.run(
                    [sys.executable, "-B", "-m", "unittest"],
                    cwd=root,
                    timeout=8,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                assert "Ran 1 test" in check.stderr
                row["unit_test"] = "passed" if check.returncode == 0 else "failed"
        rows.append(row)
    return {
        "model": "qwen4",
        "reverted": failure,
        "warnings": len(notes),
        "decisions": rows,
    }
