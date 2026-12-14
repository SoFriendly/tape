"""Serve one project from an owner's Personal copy without local provider logs."""

import hashlib
import os
import sqlite3
from datetime import UTC, datetime

from . import citations
from . import transcripts as tr
from .personal import _identity


def projects(path):
    with tr.connect(path) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        return [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT project FROM turns WHERE project<>'' ORDER BY project"
            )
        ]


def append_note(db, project, writer, key, text, evidence=""):
    """Serialize duplicate retries. A conflicting retry cannot replace an earlier note."""
    if not text.strip() or len(text) > 4096 or "\x00" in text:
        raise ValueError
    who = "note/" + _identity(writer)
    sid = hashlib.sha256(tr.encode([project, _identity(key)])).hexdigest()
    with db:
        db.execute("BEGIN IMMEDIATE")
        if evidence:
            tr.page_read(db, {"project": project}, "project", evidence, max_chars=1)
        old = db.execute(
            "SELECT * FROM turns WHERE agent=? AND session_id=? AND turn_index=0",
            (who, sid),
        ).fetchone()
        original = {"key": key, "evidence": evidence}
        if old:
            item = tr.checked(old)
            if (
                item["project"] != project
                or item["text"] != text
                or item["original"] != original
            ):
                raise ValueError
            return {"page_id": old[5], "created": False}
        item = tr.turn(
            project, who, sid, 0, datetime.now(UTC).isoformat(), "note", text, original
        )
        tr.append(db, [item], source="personal-note")
        return {"page_id": hashlib.sha256(tr.encode(item)).hexdigest(), "created": True}


def server(path, project, writer=None):
    if not project or project not in projects(path):
        raise ValueError
    allowed = {"project": project}
    app = citations.server("TAPE Personal")
    identity = path.stat()

    def access(fn, *, write=False, **params):
        try:
            if not os.path.samestat(identity, path.stat()):
                raise ValueError
            with tr.connect(path, write=write, existing=True) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                if write:
                    return append_note(db, project, writer, **params)
                db.execute("BEGIN")
                return fn(db, allowed, **params)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            return {
                "unavailable": True,
                "hint": "Use scope 'project'. Check the page, archive or note key.",
            }

    @app.tool()
    def list_projects() -> dict[str, object]:
        """The host selected one private project. Use the literal scope 'project' for Personal calls."""
        return {"scopes": ["project"], "writer": writer}

    tr.register_reads(app, access)
    if writer is not None:
        _identity(writer)

        @app.tool()
        def personal_append(
            key: str, text: str, evidence: str = ""
        ) -> dict[str, object]:
            """Append a private agent note, never a user statement. Use a unique stable key (letters, digits, _.- up to 64), up to 4096 characters of text, and optionally a supporting page ID. Use the identical key and content for retries. Do not include credentials. Notes are unverified."""
            return access(
                append_note, write=True, key=key, text=text, evidence=evidence
            )

    return app
