"""Opt-in exact GitHub status notices for a host-bound checkout."""

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .github_refs import canonical, direct_request, single_reference
from .peer import digest
from .team import Project, quiet


def _claim(cache, publisher, project, consumer, result, text):
    """Record local delivery only. Never save a user's task or GitHub body here."""
    source = digest([publisher, project])
    stamp = datetime.fromisoformat(result["snapshot"]).timestamp()
    entry = result["matches"][0]
    key = digest([source, consumer, entry["url"]])
    status = digest([entry["state"], entry["closed"], entry["advice"]])
    with closing(sqlite3.connect(cache / "github-notices.sqlite3")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS pins(source TEXT PRIMARY KEY, stamp REAL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS deliveries(key TEXT UNIQUE, status TEXT)"
        )
        last = db.execute("SELECT stamp FROM pins WHERE source=?", (source,)).fetchone()
        if last and last[0] > stamp:
            return ""
        db.execute("INSERT OR REPLACE INTO pins VALUES(?,?)", (source, stamp))
        seen = db.execute(
            "SELECT status FROM deliveries WHERE key=?", (key,)
        ).fetchone()
        if seen and seen[0] == status:
            return ""
        db.execute("INSERT OR REPLACE INTO deliveries VALUES(?,?)", (key, status))
        db.execute(
            "DELETE FROM deliveries WHERE rowid <= (SELECT max(rowid)-4096 FROM deliveries)"
        )
    return text


def status_note(config, task, consumer):
    """Limit implicit context to a single signed, fresh item in this repository."""
    if not isinstance(task, str) or len(task) > 8000 or not direct_request(task):
        return ""
    if set(config) - {"dependency"} != {"repo", "cache", "public_key", "project"}:
        raise ValueError("Expected a pinned GitHub profile")
    repo = Path(config["repo"])
    cache = Path(config["cache"])
    project = canonical(config["project"])
    if (
        not repo.is_absolute()
        or not cache.is_absolute()
        or cache.resolve().is_relative_to(repo.resolve())
    ):
        raise ValueError("Use absolute paths and a trusted cache outside the checkout")
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    publisher = bytes.fromhex(config["public_key"])
    key = Ed25519PublicKey.from_public_bytes(publisher)
    ref = single_reference(task)
    if canonical(ref["url_project"] or ref["project"] or project) != project:
        return ""
    dependency = None
    if "dependency" in config:
        # A bare number in the consumer may refer to its own issue tracker.
        if not (ref["url_project"] or ref["project"]):
            return ""
        dependency = (repo, config["dependency"])
    history = Project(
        repo,
        key,
        cache,
        timeout=3,
        allow_delta=False,
        reference=None if dependency else (project, ref["number"]),
    ).current()
    with closing(history.db):
        if not history.rows:
            return ""
        result = history.check(task, default_project=project, dependency=dependency)
    if result.get("reference") != "exact" or result["stale"]:
        return ""
    first = result["matches"][0]
    if not first["url"].lower().startswith(f"https://github.com/{project}/"):
        return ""
    return _claim(
        cache, publisher.hex(), project, consumer, result, quiet(result, task)
    )
