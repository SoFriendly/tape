"""Conservative local warnings. No network, writes to the checkout or chat search."""

import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from .auto_attempts import (
    OBSERVATION,
    change_keys,
    conditions,
    digest,
    edit_root,
    filename,
    hook_patch,
    patch_edits,
    private_dir,
    read,
    revision,
    writes,
)


def configure(before, run, remove, *, desktop=False):
    data = json.loads(before or b"{}")
    hooks = data.setdefault("hooks", {})
    for event in (
        ("UserPromptSubmit", "PreToolUse")
        if desktop
        else ("UserPromptSubmit", "PreToolUse", "Stop")
    ):
        action = {
            "hooks": [
                {
                    "type": "command",
                    "command": shlex.quote(str(run))
                    + (" prompt" if desktop else " attempts"),
                }
            ]
        }
        if desktop:
            action["hooks"][0]["timeout"] = 5
        if event == "PreToolUse":
            action["matcher"] = (
                "^(Edit|apply_patch)$"
                if desktop
                else "^(Edit|MultiEdit|Write|apply_patch)$"
            )
        items = hooks.setdefault(event, [])
        if not isinstance(items, list):
            raise TypeError("Invalid hook settings")
        if remove:
            if action in items:
                items.remove(action)
            if not items:
                del hooks[event]
        elif action not in items:
            items.append(action)
    if not hooks:
        data.pop("hooks")
    if data == json.loads(before or b"{}"):
        return before
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()


def check(root, card, current):
    sha = revision(card["git_sha"])
    files = card["touched_files"]
    status = "revision unknown"
    if sha and all(filename(root, f) == f for f in files):

        def diff(*revs):
            return subprocess.run(
                [
                    "git",
                    "--literal-pathspecs",
                    "diff",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--name-only",
                    *revs,
                    "--",
                    *files,
                ],
                cwd=root,
                capture_output=True,
                timeout=0.6,
                check=True,
                env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            ).stdout

        try:
            if diff(sha + "..HEAD"):
                status = "files changed since " + sha[:8]
            elif diff("HEAD"):
                status = "working files changed"
            else:
                status = "files unchanged"
        except (OSError, subprocess.SubprocessError):
            status = "revision unavailable"
    tags = card["conditions"]
    # Optional checkout-supplied tags. Never execute or echo checkout content.
    config = Path(root) / ".tape" / "conditions.json"
    if (
        tags
        and config.is_file()
        and config.resolve() == config
        and config.stat().st_size < 4096
    ):
        try:
            observed = json.loads(config.read_bytes())
            current = {**{k: observed[k] for k in tags if k in observed}, **current}
        except (ValueError, TypeError, OSError):
            pass
    if not tags:
        return status + "; no tags recorded"
    changed = [k for k, v in tags.items() if k in current and current[k] != v]
    if changed:
        return status + "; " + ",".join(changed) + " changed"
    if tags.items() <= current.items():
        return status + "; tags match"
    return status + "; tags unverified"


def match(root, event, cards, now):
    name = event.get("hook_event_name")
    text = ""
    targets = set()
    changes = {}
    if name == "PreToolUse":
        args = event.get("tool_input", {})
        if event.get("tool_name") in ("Edit", "Write", "MultiEdit"):
            target = filename(root, args.get("file_path"))
            targets.add(target)
            if "old_string" in args and "new_string" in args:
                changes[target] = set(
                    change_keys(args["old_string"], args["new_string"])
                )
        elif event.get("tool_name") == "apply_patch":
            for file, old, new in patch_edits(hook_patch(args)):
                changes.setdefault(filename(root, file), set()).update(
                    change_keys(old, new)
                )
            targets.update(filename(root, p) for p in writes(hook_patch(args)))
    elif name == "UserPromptSubmit":
        text = event.get("prompt", "")
        if not text or len(text) > 1800 or text.startswith(("<", "#")):
            return
        if not re.search(
            r"(?i)\b(try|change|update|add|fix|modify|implement|remove|enable|disable|edit|replace|use|retry|switch|rewrite|revisit|build|patch|refactor)\b",
            text,
        ):
            return
        targets = {
            filename(root, p) for p in re.findall(r"[\w./-]+\.[a-zA-Z0-9]+", text)
        }
    else:
        return
    words = re.findall("[a-z0-9]+", text.lower())
    for card in cards:
        if card["outcome"] in ("improved", "passed_check") or card["timestamp"] > now:
            continue
        for f in card["touched_files"]:
            if f in targets:
                if f in changes and not changes[f].intersection(
                    card.get("changes", {}).get(f, ())
                ):
                    continue
                return card, f
            if not text:
                continue
            stem = re.sub("([a-z])([A-Z])", r"\1 \2", Path(f).stem)
            terms = re.findall("[a-z0-9]+", stem.lower())
            if terms[:1] == ["test"]:
                terms = terms[1:]
            if (
                len(set(terms)) >= 2
                and sum(map(len, terms)) >= 10
                and not set(terms)
                & {
                    "test",
                    "tests",
                    "main",
                    "app",
                    "index",
                    "config",
                    "utils",
                    "readme",
                    "example",
                    "data",
                }
                and re.search(
                    r"\b(?:try|change|update|add|fix|modify|implement|remove|enable|disable|edit|replace|use|retry|switch|rewrite|revisit|build|patch|refactor) (?:the |to |a )?"
                    + " ".join(terms)
                    + r"\b",
                    " ".join(words),
                )
            ):
                return card, f


def warning(user, root, event, *, now=None, dedupe=False):
    if not Path(root).is_absolute() or str(Path(root).resolve()) != root:
        return ""
    now = time.time() if now is None else now
    hit = match(root, event, read(user, root), now)
    if not hit:
        return ""
    card, path = hit
    e = card["evidence"]
    sid = event.get("session_id")
    if dedupe and isinstance(sid, str) and sid:
        mark = private_dir(user, root) / (
            ".seen-" + digest(sid + e["session"] + str(e["turn"]))
        )
        try:
            mark.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            return ""
    sha = (card["git_sha"] or "unknown")[:8]
    state = check(root, card, conditions(event.get("prompt", "")))
    age = int((now - card["timestamp"]) // 86400)
    outcome = {
        "failed_check": "Failed check",
        "rejected": "Rejected",
        "reverted": "Reverted",
    }[card["outcome"]]
    title = (
        card["attempted_change"]
        if path == card["touched_files"][0]
        else "Edited " + path
    )
    if len(title) > 65:
        title = "Edited …" + path[-54:]
    feedback = card.get("feedback")
    observed = (
        f" User reported “{feedback['quote']}” (turn {feedback['turn']})."
        if feedback and OBSERVATION.fullmatch(feedback.get("quote", ""))
        else ""
    )
    if e.get("edit_time") and observed:
        day = time.strftime("%A %Y-%m-%d", time.localtime(e["edit_time"]))
        who = {"claude": "Claude Code", "codex": "Codex"}.get(
            card["agent"], card["agent"]
        )
        return (
            f"[TAPE] Tried {day} in {who}: {title}.{observed} Reverted. "
            f"Source {e['session'][:8]}:{e['turn']}. Conditions: {state}."
        )
    return (
        f"[TAPE] {outcome} ({age}d ago, {card['agent']}, rev {sha}): {title}. "
        f"{e['kind']}: {e['quote']}.{observed}\nConditions: {state}. Source {e['session'][:8]}:{e['turn']}."
    )


def main(home):
    try:
        event = json.loads(sys.stdin.buffer.read(512001))
        root = event.get("cwd")
        from .catalog import projects

        roots = set(projects(home).values())
        registered = root in roots
        if not registered and event.get("hook_event_name") != "PreToolUse":
            return
        if event.get("hook_event_name") == "Stop":
            from .onboarding import refresh

            refresh(home, force=True)
            return
        if (
            registered
            and event.get("hook_event_name") == "PreToolUse"
            and event.get("tool_name") == "Edit"
        ):
            root = edit_root(root, event.get("tool_input", {}).get("file_path"), roots)
        note = (
            warning(Path.home().resolve(), root, event, dedupe=True)
            if registered
            else None
        )
        if not note and event.get("hook_event_name") in (
            "UserPromptSubmit",
            "PreToolUse",
        ):
            from .drive_activity import prompt_note
            from .source_time import asks_as_of

            if not asks_as_of(event.get("prompt", "")):
                note = prompt_note(home, event, deliver=True)
                if not note:
                    from .deployment_recall import prompt_note as prior_deployment

                    note = prior_deployment(home, event)
                if not note:
                    from .prior_work import prompt_note as prior_work

                    note = prior_work(home, event, deliver=True)
        if note:
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": event["hook_event_name"],
                            "additionalContext": note,
                        }
                    }
                )
            )
    except (
        sqlite3.Error,
        TypeError,
        KeyError,
        ValueError,
        OSError,
        AttributeError,
        RecursionError,
        IndexError,
    ):
        # A damaged private index must never interrupt an edit or leak a traceback.
        return
