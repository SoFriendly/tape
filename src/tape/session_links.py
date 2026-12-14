"""Local owner confirmation for a single archived conversation at a missing path."""

import fcntl
import json
import re
from pathlib import Path

from .peer import digest


def load(home):
    path = home / "session-links.json"
    if path.is_symlink():
        raise ValueError
    return json.loads(path.read_bytes()) if path.exists() else {}


def target(folder):
    path = Path(folder)
    if path.is_absolute() and path.is_dir() and path.resolve() == path:
        info = path.stat()
        return digest([folder, info.st_dev, info.st_ino])
    return None


def binding(scope, folder, old, rows):
    if not (identity := target(folder)):
        raise ValueError
    return {"scope": scope, "proof": digest([identity, old, rows])}


def options(user, projects, session):
    from . import antigravity

    for _, old, rows in antigravity.archived(user, {session}):
        choices = []
        for scope, folder in projects.items():
            if Path(folder).name != Path(old).name or not target(folder):
                continue
            choices.append({"scope": scope, "folder": folder})
        return old, rows, choices
    raise ValueError("No corroborated history for this session")


def review(home, session, scope="", approval="", *, user=None):
    """List options, preview a link, then recheck sources under a local lock."""
    from . import catalog, local_history
    from .studio import atomic

    if not all(
        isinstance(v, str) for v in (session, scope, approval)
    ) or not re.fullmatch("[a-f0-9]{64}", session):
        raise ValueError
    with (home / ".session-links.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        links = load(home)
        before = links.get(session)
        if before:
            if scope:
                raise ValueError
            card = {"remove": before["scope"]}
            after = None
        else:
            projects = catalog.projects(home)
            old, rows, choices = options(user or Path.home(), projects, session)
            if not scope:
                if approval:
                    raise ValueError
                return {"old": old, "choices": choices}
            if scope not in {choice["scope"] for choice in choices}:
                raise ValueError
            folder = projects[scope]
            after = binding(scope, folder, old, rows)
            visible = [entry for r in rows if (entry := local_history.excerpt(r, True))]
            if not visible:
                raise ValueError
            card = {
                "old": old,
                "folder": folder,
                "scope": scope,
                "messages": len(visible),
                "first": visible[0]["source"]["timestamp"],
                "last": visible[-1]["source"]["timestamp"],
            }
        token = digest([session, before, after, card])
        if not approval:
            return {**card, "approval": token}
        if approval != token:
            raise ValueError("Source changed")
        if after:
            links[session] = after
        else:
            del links[session]
        atomic(home / "session-links.json", links)
        return {"linked": bool(after)}
