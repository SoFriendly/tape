"""Project completed Codex tool calls into bounded, reviewable metadata.

Never execute logged commands or export messages, raw input/output, IDs or paths.
The incident selector is specific to the published TAPE regression.
"""

import json
import re
from pathlib import Path

from tape import Memory

TARGET = "test_state_on_either_side_of_success"
FILES = (
    "src/tape/recall.py",
    "src/tape/bell_pages.py",
    "src/tape/video_events.py",
    "tests/test_bell_pages.py",
    "tests/test_video_events.py",
    "src/tape/play.py",
    "README.md",
)


def calls(path):
    pending = {}
    with Path(path).open() as stream:
        for line in stream:
            event = json.loads(line)
            if event.get("type") != "response_item":
                continue
            p = event["payload"]
            kind = p.get("type")
            ident = p.get("call_id")
            if not ident:
                continue
            if kind in ("function_call", "custom_tool_call"):
                text = p.get("input") or p.get("arguments") or ""
                if not isinstance(text, str):
                    text = json.dumps(text)
                tool = p.get("name")
                files = [f for f in FILES if f in text]
                edit = tool == "apply_patch" or any(
                    x in text
                    for x in (".write(", "write_text(", "cat >", "*** Update File:")
                )
                pending[ident] = {
                    "tool": tool
                    if tool
                    in ("apply_patch", "exec", "exec_command", "write_stdin", "wait")
                    else "other",
                    "operation": "edit_request"
                    if edit
                    else "test_request"
                    if "unittest" in text
                    else "tool",
                    "files_referenced": files,
                }
            elif (
                kind in ("custom_tool_call_output", "function_call_output")
                and ident in pending
            ):
                call = pending.pop(ident)
                output = p.get("output", "")
                if isinstance(output, list):
                    output = "".join(
                        x.get("text", "")
                        for x in output
                        if isinstance(x, dict) and x.get("type") == "input_text"
                    )
                if not isinstance(output, str):
                    output = ""
                text = output.replace("\\n", "\n")
                matches = re.findall(
                    r"Ran (\d{1,8}) tests? in [\d.]+s\s+(OK\b|FAILED\b)", text
                )
                if matches:
                    total, status = matches[-1]
                    call.update(
                        operation="test", tests=int(total), passed=status == "OK"
                    )
                    if "FAIL: " + TARGET in text:
                        call["regression"] = TARGET
                yield call


def incident(path):
    from collections import deque

    history = deque(maxlen=64)
    failure = None
    for call in calls(path):
        if failure is None:
            history.append(call)
            if call.get("regression") == TARGET and not call["passed"]:
                failure = call
                selected = list(history)
        else:
            selected.append(call)
            if call.get("passed") and call["tests"] == failure["tests"]:
                return selected
    raise ValueError("No matching regression and successful retry in this log")


def record(path, events):
    state = {"status": "unknown", "tests": 0, "edits": 0, "failure": None}
    batch = []
    with Memory(path) as log:
        if len(log):
            raise FileExistsError(path)
        for event in events:
            state = state.copy()
            kind = event["operation"]
            if kind == "edit_request":
                state["edits"] += 1
            if kind == "test":
                state.update(
                    status="passed" if event["passed"] else "failed",
                    tests=event["tests"],
                    failure=event.get("regression"),
                )
            batch.append((kind, state, event, event.get("passed", True)))
            if len(batch) == 64:
                log.record_many(batch)
                batch = []
        if batch:
            log.record_many(batch)
        return len(log)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(record(args.archive, calls(args.session)), "tool results archived")
