"""Private, operator-configured Codex UserPromptSubmit and Stop hooks."""

import json
import os
import re
import stat
import sys
from pathlib import Path

from .personal import Personal, asks_for_evidence
from .session_reports import capture, collect


def _absolute(value):
    path = Path(value)
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("Use canonical absolute paths")
    return path


def _owned(path):
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()


def dispatch(path, event):
    """Only the trusted file selects scope and model. No execution of transcript content."""
    name = event.get("hook_event_name")
    if name not in ("UserPromptSubmit", "Stop", "PostToolUse"):
        return {}
    config = _absolute(path)
    if not _owned(config) or config.stat().st_mode & 0o077:
        return {}
    settings = json.loads(config.read_text())
    if set(settings) != {"root", "logs", "projects"}:
        return {}
    root = _absolute(settings["root"])
    logs = _absolute(settings["logs"])
    cwd = event.get("cwd")
    policy = settings["projects"].get(cwd)
    if not policy or set(policy) - {
        "scope",
        "model",
        "provider",
        "statements",
        "locations",
        "location_max_age_seconds",
        "compact",
        "check_changes",
        "github",
        "project",
    }:
        return {}
    if (
        name == "UserPromptSubmit"
        and not asks_for_evidence(event.get("prompt"))
        and not policy.get("location_max_age_seconds")
        and "github" not in policy
    ):
        return {}
    project = _absolute(cwd)
    if any(p.is_relative_to(project) for p in (config, root, logs)):
        return {}
    if not policy.get("model") or policy["model"] != event.get("model"):
        return {}
    for option in ("statements", "compact", "check_changes"):
        if type(policy.get(option, False)) is not bool:
            return {}
    locations = policy.get("locations", [])
    if not isinstance(locations, list) or not all(
        isinstance(x, str) for x in locations
    ):
        return {}
    sid = event.get("session_id")
    if not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", sid):
        return {}
    transcript = _absolute(event["transcript_path"])
    if (
        not transcript.is_relative_to(logs)
        or not _owned(transcript)
        or not transcript.name.startswith("rollout-")
        or not transcript.name.endswith(f"-{sid}.jsonl")
    ):
        return {}
    with transcript.open("rb") as stream:
        first = json.loads(stream.readline(1024 * 1024))
    meta = first["payload"]
    if (
        first.get("type") != "session_meta"
        or meta.get("id") != sid
        or meta.get("cwd") != cwd
        or meta.get("source") not in ("exec", "cli")
        or not policy.get("provider")
        or meta.get("model_provider") != policy["provider"]
    ):
        return {}
    memory = Personal(root, policy["scope"])
    if name == "PostToolUse":
        if not policy.get("check_changes"):
            return {}
        from .changes import codex_check

        change = codex_check(memory, event, transcript, project)
        if not change:
            return {}
        return {
            "hookSpecificOutput": {"hookEventName": name, "additionalContext": change}
        }
    if name == "Stop":
        capture(
            memory,
            collect(
                [transcript],
                "codex",
                project,
                statements=policy.get("statements", False),
                locations=locations,
            ),
        )
        return {}
    if "project" in policy and policy["project"].get("repo") != cwd:
        return {}
    if "github" in policy:
        from .github_hook import status_note

        if policy["github"].get("repo") != cwd:
            return {}
        note = status_note(policy["github"], event.get("prompt"), ("codex", sid))
        if note:
            return {
                "hookSpecificOutput": {"hookEventName": name, "additionalContext": note}
            }
    if policy.get("location_max_age_seconds") is not None:
        from .location_checks import reminder

        note = reminder(
            memory,
            event.get("prompt"),
            locations,
            policy["location_max_age_seconds"],
            consumer=("codex", sid),
        )
        if note:
            return {
                "hookSpecificOutput": {"hookEventName": name, "additionalContext": note}
            }
    compact = policy.get("compact", False)
    if "project" in policy:
        from .host import combined_context

        note = combined_context(
            memory, event["prompt"], policy["project"], compact=compact
        )
    else:
        note = memory.context(event["prompt"], compact=compact)
    if not note:
        return {}
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": note}}


def main(config):
    try:
        result = dispatch(config, json.load(sys.stdin))
    except Exception as exc:  # noqa: BLE001 - a hook must not stop the host or expose input
        print(f"TAPE hook skipped ({type(exc).__name__})", file=sys.stderr)
        result = {}
    print(json.dumps(result, ensure_ascii=False))
