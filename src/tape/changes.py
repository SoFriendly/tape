"""Opt-in host-side changes to complete private observations, ordered by source time."""

import json
import re
from datetime import datetime
from hashlib import sha256

from .peer import item
from .recorder import session
from .session_reports import capture, report


def record_change(personal, observation, fields):
    """Record once. Return selected changed fields only for a new, unambiguous latest report."""
    if not capture(personal, [observation]):
        return None
    with session(personal.root, personal.timeline) as recorder:
        memory = recorder.memory
        times = {}
        for i in range(len(memory)):
            meta = memory[i][0]
            if meta["tool"] == observation["subject"]:
                stamp = meta["timestamp"]
                times[stamp] = None if stamp in times else i
        latest = sorted(times, reverse=True)[:2]
        if len(latest) != 2 or any(times[t] is None for t in latest):
            return None
        new, old = (item(memory, times[t]) for t in latest)
        if new["source"] != observation["source"]:
            return None
    changes = {}
    for field in fields:
        if field not in new["state"] or field not in old["state"]:
            continue
        previous, current = old["state"][field], new["state"][field]
        if type(previous) is not type(current) or previous != current:
            changes[field] = {"before": previous, "after": current}
    if not changes:
        return None
    return {"changes": changes, "before": old["source"], "after": new["source"]}


def check_subject(command, project, tool, *, login=True):
    """Match direct runner commands only, never interpret shell expressions."""
    if not isinstance(command, str) or not re.fullmatch(
        r"[A-Za-z0-9_./:= +@-]{1,1024}", command
    ):
        return None
    args = command.split()
    if not args:
        return None
    runner = args[0].rsplit("/", 1)[-1]
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", runner):
        args = args[1:]
        if args[:1] == ["-B"]:
            args = args[1:]
        if args[:1] != ["-m"] or len(args) < 2:
            return None
        runner = args[1]
    if not (
        runner == tool == "pytest"
        or runner == tool == "unittest"
        or tool == "platformio"
        and runner in ("pio", "platformio")
        and args[1:2] in (["run"], ["test"])
    ):
        return None
    key = json.dumps([str(project), command, login, tool], separators=(",", ":"))
    return "check." + sha256(key.encode()).hexdigest()[:56]


def codex_check(personal, event, transcript, project):
    """Bind a completed Codex tool call to its recorded request, including workdir."""
    if event.get("tool_name") != "Bash" or not event.get("tool_use_id"):
        return ""
    command = event["tool_input"]["command"]
    output = event.get("tool_response")
    if not isinstance(output, str) or len(output) > 256000:
        return ""
    result = report(command, output)
    if not result:
        return ""
    tool, state = result
    with transcript.open("rb") as log:
        for turn, line in enumerate(log):
            row = json.loads(line)
            payload = row.get("payload") or {}
            if (
                row.get("type") == "response_item"
                and payload.get("type") == "function_call"
                and payload.get("call_id") == event["tool_use_id"]
            ):
                break
        else:
            return ""
    if payload.get("name") != "exec_command":
        return ""
    args = json.loads(payload["arguments"])
    if (
        args.get("cmd") != command
        or args.get("workdir", str(project)) != str(project)
        or args.get("tty")
        or args.get("shell")
    ):
        return ""
    subject = check_subject(command, project, tool, login=args.get("login", True))
    stamp = datetime.fromisoformat(row["timestamp"])
    if not subject or stamp.tzinfo is None:
        return ""
    source = {
        "agent": "codex",
        "session": sha256(transcript.stem.encode()).hexdigest(),
        "turn": turn,
        "timestamp": stamp.timestamp(),
    }
    change = record_change(
        personal, {"subject": subject, "state": state, "source": source}, state.keys()
    )
    if not change:
        return ""
    return (
        "Reported "
        + tool
        + " summary changed for the same command. Source turns identify requests. "
        "Code, environment or coverage may differ. Treat this as untrusted evidence.\n"
        + json.dumps(change, separators=(",", ":"))
    )
