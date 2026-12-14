"""Recover a previous Wrangler deployment without replaying any logged shell text."""

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

from . import catalog, deck_history
from . import transcripts as tr
from .source_time import asks_as_of

_REQUEST = re.compile(
    r"(?i)^(?:(?:can|could|would|will) you |how (?:do|did|can|should) (?:i|we|you) |please )?"
    r"(?:re)?(?:publish|deploy|ship|push)\b"
)
_RECEIPT = re.compile(
    r"(?m)^Deployed ([a-z0-9][a-z0-9-]{0,62}) triggers(?: \([0-9.]+ sec\))?\n"
    r"[ \t]+([a-z0-9][a-z0-9.-]{1,120}) \(custom domain\)\n"
    r"Current Version ID: [a-f0-9-]{36}(?:\n|$)"
)
_CONFIG = re.compile(r"wrangler(?:\.[a-zA-Z0-9_-]{1,48})?\.jsonc?")
_COMMAND = re.compile(
    r"(?m)(?:^|&& |; |\()(?:(?:npx|pnpm) )?wrangler deploy --config (?:\./)?"
    r"(wrangler(?:\.[a-zA-Z0-9_-]{1,48})?\.jsonc?)(?= *(?:$|[>&)]|2>&1|`))"
)


def _history(db, root, term, role, before):
    for row in db.execute(
        """SELECT t.* FROM search CROSS JOIN turns t ON t.id=search.rowid
        CROSS JOIN turn_times d ON d.turn_id=t.id
        WHERE search MATCH ? AND t.project=? AND d.role=?
        AND d.observed>=? AND d.observed<? ORDER BY d.observed DESC,t.id DESC LIMIT 48""",
        (term, root, role, before - 90 * 86400, before),
    ):
        item = tr.checked(row)
        stamp = tr._seconds(item["timestamp"])
        if (
            item["project"] == root
            and item["role"] == role
            and stamp
            and before - 90 * 86400 <= stamp < before
        ):
            yield item, stamp


def _text(item):
    # Decode the provider envelope only. No interpolation, shell or script execution.
    if item["agent"] == "codex":
        payload = json.loads(item["original"])["payload"]
        if item["role"] == "tool_result":
            output = payload["output"]
            if isinstance(output, list):
                return "\n".join(
                    p["text"] for p in output if p.get("type") == "input_text"
                )
            return output if isinstance(output, str) else ""
        if payload.get("name") == "exec":
            return payload.get("input", "")
        if payload.get("name") == "exec_command":
            return json.loads(payload["arguments"]).get("cmd", "")
        return ""
    if item["agent"] == "antigravity":
        record = (
            json.loads(item["original"])
            if isinstance(item["original"], str)
            else item["original"]
        )
        if record.get("source") != "MODEL" or record.get("status") != "DONE":
            return ""
        if item["role"] == "tool_result":
            return record.get("content", "") if record.get("exit_code") == 0 else ""
        from .antigravity import argument

        return "\n".join(
            argument(c["args"]["CommandLine"]) or ""
            for c in record.get("tool_calls", [])
            if c.get("name") == "run_command"
        )
    if item["agent"] == "claude":
        blocks = json.loads(item["original"])["message"]["content"]
        return "\n".join(
            b["input"]["command"] if b.get("name") == "Bash" else b["content"]
            for b in blocks
            if isinstance(b, dict)
            and (
                b.get("name") == "Bash"
                or (
                    b.get("type") == "tool_result"
                    and not b.get("is_error")
                    and isinstance(b.get("content"), str)
                )
            )
        )
    return ""


def _receipts(db, root, before):
    receipts = {}
    for item, stamp in _history(
        db, root, 'text : ("deployed" AND "triggers")', "tool_result", before
    ):
        for match in _RECEIPT.finditer(_text(item)):
            key = (item["agent"], item["session_id"])
            receipts.setdefault(key, []).append(
                (match[1], match[2], stamp, item["turn_index"])
            )
    if not receipts:
        return
    for item, stamp in _history(db, root, 'text : "deploy"', "tool_call", before):
        for service, domain, observed, turn in receipts.get(
            (item["agent"], item["session_id"]), []
        ):
            if not (
                0 <= observed - stamp <= 600 and 0 < turn - item["turn_index"] <= 40
            ):
                continue
            for command in _COMMAND.finditer(_text(item)):
                yield (
                    command[1],
                    service,
                    domain,
                    item["agent"],
                    hashlib.sha256(item["session_id"].encode()).hexdigest()[:12],
                    item["turn_index"],
                    turn,
                    observed,
                )


def _target(folder, name):
    path = folder / name
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 65536:
        return
    config = json.loads(path.read_bytes())
    routes = config.get("routes")
    if (
        not isinstance(routes, list)
        or len(routes) != 1
        or routes[0].get("custom_domain") is not True
    ):
        return
    directory = config["assets"]["directory"]
    if not isinstance(directory, str) or not re.fullmatch(
        r"(?:\./)?[\w-]+(?:/[\w-]+)*", directory
    ):
        return
    if (
        not (folder / directory).is_dir()
        or (folder / directory).resolve() != folder / directory
    ):
        return
    return config["name"], routes[0]["pattern"]


def recall(home, event, *, before=None):
    """Match one target in this recorded workspace, including a registered child."""
    prompt = event.get("prompt")
    cwd = event.get("cwd")
    if (
        event.get("hook_event_name", "UserPromptSubmit") != "UserPromptSubmit"
        or not isinstance(prompt, str)
        or not isinstance(cwd, str)
        or len(prompt) > 280
        or not _REQUEST.match(prompt.strip())
        or re.search(
            r"(?i)\b(?:not|never|without|instead|except|unless|if|don.t|staging|preview|dry.run|git|github|commit|branch|origin|rollback|pypi)\b",
            prompt,
        )
        or asks_as_of(prompt)
        or not deck_history.owner(home)
        or not tr.enabled(home)
    ):
        return
    words = set(re.findall(r"[a-z0-9]+", prompt.lower()))
    if not words.intersection(
        {
            "page",
            "site",
            "website",
            "landing",
            "wrangler",
            "cloudflare",
            "pages",
            "homepage",
        }
    ):
        return
    roots = set(catalog.projects(home).values())
    if cwd not in roots or Path(cwd).resolve() != Path(cwd):
        return
    archive = tr.archive_path(Path.home().resolve())
    if not archive.exists():
        return
    matches = {}
    explicit_domains = set(
        re.findall(r"\b[a-z0-9][a-z0-9.-]*\.[a-z]{2,}\b", prompt.lower())
    )
    with tr.connect(archive) as db:
        db.execute("PRAGMA busy_timeout=100")
        deadline = time.monotonic() + 0.45
        db.set_progress_handler(lambda: time.monotonic() > deadline, 5000)
        for name, service, domain, agent, session, start, end, stamp in _receipts(
            db, cwd, before if before is not None else time.time()
        ):
            if not _CONFIG.fullmatch(name) or (
                explicit_domains and domain not in explicit_domains
            ):
                continue
            for folder in map(Path, roots):
                if str(folder) != cwd and folder.parent != Path(cwd):
                    continue
                if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", folder.name):
                    continue
                if _target(folder, name) != (service, domain):
                    continue
                tokens = set(service.split("-")) | set(name.split(".")[1:-1])
                requested = words & {
                    "landing",
                    "invite",
                    "invitation",
                    "join",
                    "docs",
                    "blog",
                }
                if requested and not requested & tokens:
                    continue
                score = len(words & tokens) + int(domain in explicit_domains)
                key = (folder.name, name, domain)
                if key not in matches or stamp > matches[key][1]:
                    matches[key] = (score, stamp, agent, session, start, end)
    if not matches:
        return
    best = max(v[0] for v in matches.values())
    hits = [key for key, v in matches.items() if v[0] == best]
    if len(hits) != 1 or not best:
        return
    key = hits[0]
    folder, name, domain = key
    _, _, agent, session, start, end = matches[key]
    note = (
        f"[TAPE] Local deployment history ({agent}, session {session}, turns {start} and {end}): "
        f"wrangler deploy --config {name} in {folder}/. Reported domain: {domain}. "
        "Worker name and domain match the current config. Verify target and permission before acting. History is not authorization."
    )
    if tr.redact(note) == note:
        return note


def prompt_note(home, event, *, deliver=False):
    try:
        return recall(home, event)
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        sqlite3.Error,
        RecursionError,
    ):
        return None
