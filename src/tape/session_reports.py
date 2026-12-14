"""TAPE Recorder · Extract bounded, attributed terminal reports from opt-in local session logs."""

import argparse
import json
import os
import re
import time
from datetime import datetime
from hashlib import sha256
from pathlib import Path

# Keep collection independent of the model. These are reported outcomes, not attestations.
_SUMMARIES = {
    "platformio": re.compile(
        r"(?m)^=+\s*\[(SUCCESS|FAILED)\] Took [0-9.]+ seconds\s*=+\s*$"
    ),
    "unittest": re.compile(r"(?m)^Ran (\d{1,8}) tests? in [\d.]+s\s+(OK|FAILED)\b"),
    "pytest": re.compile(
        r"(?m)^(?:=+ )?((?:\d+ (?:passed|failed|skipped|errors?|warnings?|xfailed|xpassed|subtests passed)(?:, )?)+) in [0-9.]+s(?: =+)?\s*$"
    ),
}
_COMMANDS = {
    "platformio": re.compile(r"\b(?:pio|platformio)\s+(?:run|test)\b"),
    "unittest": re.compile(r"\bunittest\b"),
    "pytest": re.compile(r"\bpytest\b"),
}


def report(command, output):
    if not isinstance(command, str) or not isinstance(output, str):
        return None
    matches = []
    for tool, pattern in _SUMMARIES.items():
        if _COMMANDS[tool].search(command):
            matches.extend((tool, m) for m in pattern.finditer(output))
    if len(matches) != 1:
        return None
    tool, match = matches[0]
    if tool == "platformio":
        state = {"result": "passed" if match[1] == "SUCCESS" else "failed"}
    elif tool == "unittest":
        state = {
            "tests": int(match[1]),
            "result": "passed" if match[2] == "OK" else "failed",
        }
    else:
        counts = {
            key: int(n)
            for n, key in re.findall(r"(\d+) ([a-z]+(?: passed)?)", match[1])
        }
        failed = sum(counts.get(k, 0) for k in ("failed", "errors", "error"))
        if not failed and not counts.get("passed"):
            return None
        state = {
            "passed": counts.get("passed", 0),
            "result": "failed" if failed else "passed",
        }
    return tool, state


def terminal(row, agent, pending, *, on_output=None, on_pair=None):
    def paired(command, output):
        if isinstance(command, str) and command.strip():
            if on_output:
                on_output(output)
            if on_pair:
                on_pair(command, output)
        return report(command, output)

    if agent == "codex":
        if row.get("type") != "response_item":
            return None
        payload = row.get("payload") or {}
        ident = payload.get("call_id")
        if not ident:
            return None
        if payload.get("type") in ("custom_tool_call", "function_call") and payload.get(
            "name"
        ) in ("exec", "exec_command"):
            pending[ident] = payload.get("input") or payload.get("arguments")
        elif payload.get("type") in ("custom_tool_call_output", "function_call_output"):
            command = pending.pop(ident, None)
            out = payload.get("output")
            if isinstance(out, list):
                out = "".join(
                    x.get("text", "")
                    for x in out
                    if isinstance(x, dict) and x.get("type") == "input_text"
                )
            if isinstance(out, str):
                return paired(command, out.replace("\\n", "\n"))
        return None
    if row.get("isSidechain") or row.get("isMeta"):
        return None
    blocks = (row.get("message") or {}).get("content")
    if not isinstance(blocks, list):
        return None
    if row.get("type") == "assistant":
        for block in blocks:
            if (
                block.get("type") == "tool_use"
                and block.get("name") == "Bash"
                and block.get("id")
            ):
                pending[block["id"]] = block.get("input", {}).get("command")
    elif row.get("type") == "user":
        ids = [x.get("tool_use_id") for x in blocks if x.get("type") == "tool_result"]
        if len(ids) != 1:
            return None
        command = pending.pop(ids[0], None)
        result = row.get("toolUseResult")
        if not isinstance(result, dict) or result.get("interrupted"):
            return None
        return paired(
            command,
            str(result.get("stdout", "")) + "\n" + str(result.get("stderr", "")),
        )
    return None


def observations(
    path,
    agent,
    project,
    *,
    statements=False,
    locations=(),
    include_subdirs=False,
    user_extractor=None,
    dialogue=False,
    local_review=False,
    review_hash=False,
    artifact_index=None,
    image_context=False,
):
    """Use zero-based file lines as source turns. Never persist commands or raw stdout."""
    from . import antigravity

    if agent not in ("codex", "claude", *antigravity.ROOTS):
        raise ValueError("Unknown log format")
    if path.is_symlink() or "subagents" in path.parts or path.name.startswith("agent-"):
        return
    if (artifact_index is not None or image_context) and not (
        local_review and dialogue and not isinstance(project, dict)
    ):
        raise ValueError("Tool context requires single-project local review")
    from .image_context import ImageTrail

    images = (
        image_context
        if isinstance(image_context, ImageTrail)
        else ImageTrail()
        if image_context
        else None
    )
    pair_scan = getattr(artifact_index, "scan_pair", None)
    pending = {}
    authorized = False
    segment = 0
    routed = isinstance(project, dict)
    scope = None

    def allowed(cwd):
        nonlocal scope, segment
        if not isinstance(cwd, str) or not Path(cwd).is_absolute():
            return False
        candidate = Path(cwd)
        if ".." in candidate.parts:
            return False
        if routed:
            current = project.get(str(candidate))
            if scope != current:
                segment += 1
                pending.clear()
            scope = current
            return current is not None
        return candidate == project or (
            include_subdirs
            and candidate.resolve().is_relative_to(project.resolve())
            and candidate.is_relative_to(project)
        )

    if agent in antigravity.ROOTS:
        for row in antigravity.observations(path, agent, allowed):
            yield (scope, row) if routed else row
        return
    with path.open("rb") as src:
        for turn, line in enumerate(src):
            if not line.endswith(b"\n"):
                break
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if agent == "codex":
                if row.get("type") == "session_meta":
                    meta = row.get("payload") or {}
                    if (
                        isinstance(meta.get("source"), dict)
                        and "subagent" in meta["source"]
                    ):
                        return
                    segment += 1
                    if images:
                        images.reset()
                    authorized = allowed(meta.get("cwd"))
                    pending.clear()
                elif row.get("type") == "turn_context" and "cwd" in (
                    row.get("payload") or {}
                ):
                    authorized = allowed(row["payload"]["cwd"])
            elif "cwd" in row:
                authorized = allowed(row["cwd"])
            if not authorized:
                if images:
                    images.reset()
                segment += 1
                pending.clear()
                continue
            if images and isinstance(row.get("timestamp"), str):
                try:
                    timepoint = datetime.fromisoformat(row["timestamp"])
                    if timepoint.tzinfo is not None:
                        images.observe(row, agent, turn + 1, timepoint.timestamp())
                except ValueError:
                    images.reset()
            hits = []
            result = terminal(
                row,
                agent,
                pending,
                on_output=(
                    lambda text, hits=hits: hits.extend(artifact_index.scan(text))
                )
                if artifact_index and not pair_scan
                else None,
                on_pair=(
                    lambda command, output, hits=hits: hits.extend(
                        pair_scan(command, output)
                    )
                )
                if pair_scan
                else None,
            )
            if hits and not result:
                result = ("local.artifact", {})
            if local_review and not result:
                from .local_history import local_message

                result = local_message(row, agent)
            elif (statements or user_extractor) and not result:
                from .statements import extract, message

                text = message(row, agent)
                result = (
                    user_extractor(text) if user_extractor else extract(text, locations)
                )
            if dialogue:
                from .local_history import final_reply

                if not result:
                    result = final_reply(row, agent)
                if result:
                    result = (result[0], {**result[1], "segment": segment})
            if not result or not isinstance(row.get("timestamp"), str):
                continue
            try:
                stamp = datetime.fromisoformat(row["timestamp"])
            except ValueError:
                continue
            if stamp.tzinfo is None:
                continue
            subject, state = result
            observation = {
                "subject": subject,
                "state": state,
                "source": {
                    "agent": agent,
                    "session": sha256(path.stem.encode()).hexdigest(),
                    "turn": turn,
                    "timestamp": stamp.timestamp(),
                },
            }
            if images and subject == "local.user":
                from .local_history import excerpt

                if not excerpt(observation, dialogue):
                    images.reset()
                else:
                    if context := images.context():
                        observation["image_context"] = context
                    if state.get("images"):
                        observation["attachment_refs"] = images.attachments(
                            row, agent, turn + 1
                        )
            if local_review and routed and subject == "local.user":
                observation["segment"] = segment
            if hits:
                observation["artifact_hits"] = hits
            if local_review and review_hash:
                observation["line_digest"] = sha256(line).hexdigest()
            yield (scope, observation) if routed else observation


def collect(
    paths,
    agent,
    project,
    *,
    statements=False,
    locations=(),
    include_subdirs=False,
    user_extractor=None,
):
    rows = []
    for path in paths:
        try:
            rows.extend(
                observations(
                    path,
                    agent,
                    project,
                    statements=statements,
                    locations=locations,
                    include_subdirs=include_subdirs,
                    user_extractor=user_extractor,
                )
            )
        except FileNotFoundError:
            continue
    return sorted(rows, key=lambda r: r["source"]["timestamp"])


def capture(personal, rows):
    from .peer import LIMIT, merge

    count = 0
    for offset in range(0, len(rows), LIMIT):
        batch = rows[offset : offset + LIMIT]
        count += merge(
            personal,
            {
                "version": 1,
                "scope": personal.scope,
                "rows": batch,
                "offset": 0,
                "anchor": None,
                "more": False,
            },
            0,
            None,
        )
    return count


def main(argv=None, *, prog=None):
    from . import antigravity
    from .personal import Personal

    os.umask(0o077)
    cmd = argparse.ArgumentParser(prog=prog, description=__doc__)
    cmd.add_argument("--root", type=Path, help="Separate check-report store (optional)")
    cmd.add_argument("--scope", required=True)
    cmd.add_argument("--project", type=Path, required=True)
    cmd.add_argument("--logs", type=Path, required=True)
    cmd.add_argument(
        "--agent",
        choices=["codex", "claude", "opencode", "hermes", *antigravity.ROOTS],
        required=True,
    )
    cmd.add_argument("--interval", type=int, default=0)
    cmd.add_argument(
        "--statements",
        action="store_true",
        help="Opt in to storing selected private user quotes in this scope",
    )
    cmd.add_argument(
        "--location",
        action="append",
        default=[],
        help="Named single-occupant slot to watch with --statements",
    )
    cmd.add_argument(
        "--include-subdirs",
        action="store_true",
        help="Include working directories under the configured project, excluding symlinks outside it",
    )
    a = cmd.parse_args(argv)
    if a.agent in antigravity.ROOTS and a.statements:
        cmd.error("Antigravity capture accepts terminal summaries only")
    if a.location and not a.statements:
        cmd.error("--location requires --statements")
    sql = a.agent in ("opencode", "hermes")
    if a.interval < 0 or not (a.logs.is_file() if sql else a.logs.is_dir()):
        cmd.error("Check interval and log directory")
    from .transcripts import scan

    personal = Personal(a.root, a.scope) if a.root and not sql else None
    previous = {}
    while True:
        archive = scan(
            Path.home().resolve(),
            {a.scope: str(a.project.resolve())},
            agent=a.agent,
            logs=a.logs.absolute(),
        )
        if personal is None:
            print(json.dumps(archive), flush=True)
            if not a.interval:
                break
            time.sleep(a.interval)
            continue
        changed = {}
        paths = (
            antigravity.transcripts(a.logs)
            if a.agent in antigravity.ROOTS
            else a.logs.rglob("*.jsonl")
        )
        for path in paths:
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            stamp = (st.st_size, st.st_mtime_ns)
            if previous.get(path) != stamp:
                changed[path] = stamp
        reports = collect(
            changed,
            a.agent,
            a.project.absolute(),
            statements=a.statements,
            locations=a.location,
            include_subdirs=a.include_subdirs,
        )
        added = capture(personal, reports)
        previous.update(changed)
        print(
            json.dumps(
                {"reports": len(reports), "added": added, "transcripts": archive}
            ),
            flush=True,
        )
        if not a.interval:
            break
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
