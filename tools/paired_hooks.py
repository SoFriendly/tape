"""Upgrade only previously enabled TAPE prompt hooks on a paired installation."""

import argparse
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply verified registrations. Default is a dry run.",
    )
    args = parser.parse_args()
    user = Path.home().resolve()
    root = user / ".local/share/tape-studio"
    sys.path.insert(0, str((root / "current").resolve(strict=True)))
    from tape.client_settings import paired_hooks, update

    run = root / "run"
    if not run.is_file():
        raise SystemExit("Paired launcher unavailable")
    for tool, filename in (
        ("apply_patch", ".codex/hooks.json"),
        ("Edit", ".claude/settings.json"),
    ):
        path = user / filename
        if not path.is_file():
            continue
        if path.resolve() != path:
            raise ValueError("Refusing to replace linked settings")
        original = path.read_bytes()
        updated = paired_hooks(original, run, existing_only=True)
        command = shlex.join([str(run), "prompt"])
        entries = [
            h
            for g in json.loads(updated).get("hooks", {}).get("PreToolUse", [])
            if g.get("matcher") == "^(Edit|apply_patch)$"
            for h in g.get("hooks", [])
            if h.get("command") == command
        ]
        if not entries:
            print(filename, "no paired prompt hook")
            continue
        if len(entries) != 1 or not re.fullmatch("^(Edit|apply_patch)$", tool):
            raise ValueError("Unexpected duplicate registration")
        # Do not execute arbitrary commands from a settings file.
        result = subprocess.run(
            [str(run), "prompt"],
            input=json.dumps(
                {
                    "hook_event_name": "PreToolUse",
                    "tool_name": tool,
                    "cwd": "/",
                    "tool_input": {},
                }
            ),
            text=True,
            capture_output=True,
            timeout=5,
            check=True,
        )
        if json.loads(result.stdout) != {}:
            raise ValueError("Unexpected context on empty edit")
        if args.apply:
            update(path, original, updated)
        print(
            filename,
            "unchanged"
            if updated == original
            else "updated"
            if args.apply
            else "would update",
        )


if __name__ == "__main__":
    main()
