"""Extract numeric reports from adjacent, completed Antigravity command pairs."""

import json
from datetime import datetime
from hashlib import sha256

ROOTS = {
    "antigravity": ".gemini/antigravity-cli/brain",
    "antigravity-app": ".gemini/antigravity/brain",
    "antigravity-ide": ".gemini/antigravity-ide/brain",
}
TRANSCRIPT = ".system_generated/logs/transcript.jsonl"


def transcripts(root):
    for path in root.glob("*/" + TRANSCRIPT):
        if not any(p.is_symlink() for p in (path, *path.parents[:3])):
            yield path


def argument(value):
    # CLI 1.5.27 stores individual tool arguments as JSON-encoded strings.
    if not isinstance(value, str):
        return None
    if value.startswith('"'):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def pair(earlier, current, allowed):
    from .session_reports import report

    if (
        earlier.get("type") != "PLANNER_RESPONSE"
        or current.get("type") != "RUN_COMMAND"
    ):
        return None
    for step in (earlier, current):
        if (
            step.get("source") != "MODEL"
            or step.get("status") != "DONE"
            or step.get("truncated_fields")
            or type(step.get("step_index")) is not int
        ):
            return None
    if current["step_index"] != earlier["step_index"] + 1:
        return None
    calls = earlier.get("tool_calls")
    if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict):
        return None
    call = calls[0]
    args = call.get("args")
    if (
        call.get("name") != "run_command"
        or not isinstance(args, dict)
        or not allowed(argument(args.get("Cwd")))
    ):
        return None
    return report(argument(args.get("CommandLine")), current.get("content"))


def observations(path, agent, allowed):
    if (
        "/".join(path.parts[-3:]) != TRANSCRIPT
        or len(path.parts) < 4
        or any(p.is_symlink() for p in (path, *path.parents[:3]))
    ):
        return
    session = sha256(path.parents[2].name.encode()).hexdigest()
    previous = {}
    with path.open("rb") as src:
        for turn, line in enumerate(src):
            if not line.endswith(b"\n"):
                break
            try:
                row = json.loads(line)
            except ValueError:
                previous = {}
                continue
            if not isinstance(row, dict):
                previous = {}
                continue
            result = pair(previous, row, allowed)
            previous = row
            if not result:
                continue
            try:
                stamp = datetime.fromisoformat(row.get("created_at", ""))
            except (TypeError, ValueError):
                continue
            if stamp.tzinfo is None:
                continue
            subject, state = result
            yield {
                "subject": subject,
                "state": state,
                "source": {
                    "agent": agent,
                    "session": session,
                    "turn": turn,
                    "timestamp": stamp.timestamp(),
                },
            }


def _request(row):
    """Strict observed CLI wrapper. Never expose appended metadata or hook steps."""
    if (
        row.get("source") != "USER_EXPLICIT"
        or row.get("status") != "DONE"
        or row.get("truncated_fields")
    ):
        return None
    content = row.get("content")
    if (
        not isinstance(content, str)
        or not content.startswith("<USER_REQUEST>\n")
        or not content.endswith("\n</ADDITIONAL_METADATA>")
    ):
        return None
    text, sep, _ = content.removeprefix("<USER_REQUEST>\n").partition(
        "\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n"
    )
    if not sep or any(
        content.count(tag) != 1
        for tag in (
            "<USER_REQUEST>",
            "</USER_REQUEST>",
            "<ADDITIONAL_METADATA>",
            "</ADDITIONAL_METADATA>",
        )
    ):
        return None
    if (
        not text.strip()
        or "[TAPE automatic evidence]" in text
        or "<SYSTEM_MESSAGE>" in text
    ):
        return None
    return text


def _unassigned(path, agent):
    session = sha256(path.parents[2].name.encode()).hexdigest()
    segment = 0
    with path.open("rb") as src:
        for turn, line in enumerate(src):
            if not line.endswith(b"\n"):
                break
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    segment += 1
                    continue
                if row.get("type") != "USER_INPUT":
                    continue
                text = _request(row)
                stamp = datetime.fromisoformat(row.get("created_at", ""))
                if (
                    not text
                    or stamp.tzinfo is None
                    or not 0 <= stamp.timestamp() < 253402300800
                ):
                    segment += 1
                    continue
            except (ValueError, TypeError, OverflowError, RecursionError):
                segment += 1
                continue
            yield (
                None,
                {
                    "subject": "local.user",
                    "state": {"text": text, "segment": segment},
                    "source": {
                        "agent": agent,
                        "turn": turn,
                        "timestamp": stamp.timestamp(),
                        "session": session,
                    },
                },
            )


def unassigned(user):
    """Owner-only on-demand reads. A command directory cannot bind a conversation."""
    for agent, folder in ROOTS.items():
        root = user / folder
        if not root.is_dir() or root.resolve() != user.resolve() / folder:
            continue
        for path in transcripts(root):
            if path.is_file():
                yield _unassigned(path, agent)


def _workspaces(db):
    from pathlib import Path
    from urllib.parse import unquote, urlsplit

    for session, raw in db.execute("""
        SELECT conversation_id,workspace_uris FROM conversation_summaries
        WHERE nesting_depth=0 AND coalesce(parent_conversation_id,'')=''
        AND coalesce(battle_id,'')=''
    """):
        try:
            entries = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if (
            isinstance(entries, list)
            and len(entries) == 1
            and isinstance(entries[0], str)
        ):
            path = Path(unquote(urlsplit(entries[0]).path))
            if (
                path.is_absolute()
                and path.as_uri() == entries[0]
                and ".." not in path.parts
                and str(path).isprintable()
            ):
                yield session, str(path)


def _history(path):
    """Temporary corroboration only. Treat even unregistered paths as competitors."""
    from collections import defaultdict

    events = defaultdict(list)
    with path.open("rb") as src:
        for line in src:
            if not line.endswith(b"\n"):
                continue
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("type") is not None:
                continue
            text, stamp = event.get("display"), event.get("timestamp")
            if isinstance(text, str) and type(stamp) is int:
                events[sha256(text.encode()).digest()].append(
                    (stamp, event.get("workspace"))
                )
    return events


def _verified(path, history, folder):
    gap = 0
    for _, row in _unassigned(path, "antigravity"):
        state = row["state"]
        instant = row["source"]["timestamp"] * 1000
        candidates = [
            workspace
            for stamp, workspace in history.get(
                sha256(state["text"].encode()).digest(), ()
            )
            if abs(instant - stamp) < 60000
        ]
        if candidates != [folder]:
            gap += 1
            continue
        state["segment"] += gap
        yield row


def _sessions(user, accept):
    """Local CLI dialogue requires conversation and per-turn workspace agreement."""
    import sqlite3
    from contextlib import closing

    root = user / ROOTS["antigravity"]
    dbpath = root.parent / "conversation_summaries.db"
    history = root.parent / "history.jsonl"
    if (
        not root.is_dir()
        or root.resolve() != user.resolve() / ROOTS["antigravity"]
        or any(p.is_symlink() or not p.is_file() for p in (dbpath, history))
    ):
        return
    with closing(
        sqlite3.connect(dbpath.as_uri() + "?mode=ro", uri=True, timeout=1)
    ) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        sessions = dict(_workspaces(db))
    events = None
    for path in transcripts(root):
        if not (binding := sessions.get(path.parents[2].name)):
            continue
        if not accept(path, binding):
            continue
        if events is None:
            events = _history(history)
        rows = list(_verified(path, events, binding))
        if rows:
            yield path, binding, rows


def _session(path):
    return sha256(path.parents[2].name.encode()).hexdigest()


def archived(user, sessions):
    from pathlib import Path

    def accept(path, old):
        return (
            _session(path) in sessions
            and not Path(old).exists()
            and not Path(old).is_symlink()
        )

    yield from _sessions(user, accept)


def indexed(user, projects, keys=None, *, home=None):
    """Keep live workspace matches separate from explicitly linked historical turns."""
    import sqlite3

    from . import session_links
    from .peer import digest

    folders = {}
    for scope, folder in projects.items():
        folders[folder] = None if folder in folders else scope

    def key(path, folder):
        return digest(["antigravity-dialogue", str(path), folder])

    def accept(path, folder):
        return (
            folders.get(folder) is not None
            and (keys is None or key(path, folder) in keys)
            and session_links.target(folder)
        )

    try:
        for path, folder, rows in _sessions(user, accept):
            yield key(path, folder), folders[folder], rows
        if home is None or not (links := session_links.load(home)):
            return
        for path, old, rows in archived(user, links):
            link = links[_session(path)]
            scope = link["scope"]
            folder = projects.get(scope)
            if (
                folder
                and accept(path, folder)
                and session_links.binding(scope, folder, old, rows) == link
            ):
                yield key(path, folder), scope, rows
    except (OSError, sqlite3.Error, ValueError, RecursionError):
        if keys is None:
            raise
