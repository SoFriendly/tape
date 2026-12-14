"""Read OpenCode main-session dialogue locally. Never materialize tool or reasoning text."""

import sqlite3
from contextlib import closing
from itertools import groupby

from .peer import digest

DB = ".local/share/opencode/opencode.db"

# Source turns count *all* messages, even though only user and final text
# can reach Deck. Keep sessions apart and match both keys when joining parts.
_QUERY = """
WITH messages AS (
 SELECT m.id, m.session_id, m.time_created,
        row_number() OVER(PARTITION BY m.session_id ORDER BY m.time_created,m.id)-1 AS turn,
        json_extract(m.data,'$.role') AS role,
        json_extract(m.data,'$.parentID') AS parent,
        json_extract(m.data,'$.finish')='stop'
          AND json_type(m.data,'$.time.completed')='integer'
          AND json_extract(m.data,'$.path.cwd')=s.directory
          AND json_extract(m.data,'$.error') IS NULL
          AND NOT coalesce(json_extract(m.data,'$.summary')=1,0) AS final,
        coalesce(json_extract(m.data,'$.synthetic'),0) OR coalesce(json_extract(m.data,'$.ignored'),0) AS hidden
 FROM message m JOIN session s ON m.session_id=s.id
 WHERE s.parent_id IS NULL AND s.directory=? AND s.revert IS NULL
)
SELECT m.session_id,m.turn,m.id,m.role,m.parent,m.time_created,
       CASE WHEN NOT m.hidden AND count(p.id)=1
            THEN max(CASE WHEN json_type(p.data,'$.text')='text'
                           AND NOT coalesce(json_extract(p.data,'$.synthetic'),0)
                           AND NOT coalesce(json_extract(p.data,'$.ignored'),0)
                           AND length(json_extract(p.data,'$.text'))<=CASE WHEN m.role='assistant' THEN ? ELSE 1200 END
                      THEN json_extract(p.data,'$.text') END)
       END
FROM messages m LEFT JOIN part p ON p.message_id=m.id AND p.session_id=m.session_id
    AND json_extract(p.data,'$.type')='text'
WHERE m.role='user' OR (? AND m.role='assistant' AND m.final)
GROUP BY m.session_id,m.turn ORDER BY m.session_id,m.turn
"""


# v2 has no parentID on final replies. Only pair a completed text reply
# immediately following a user record. All message types count for citations.
_V2_QUERY = """
WITH messages AS (
 SELECT m.id,m.session_id,m.time_created,m.type,m.data,
        row_number() OVER w - 1 AS turn, lag(m.id) OVER w AS parent
 FROM session_message m JOIN session_v2 s ON s.id=m.session_id
 WHERE s.directory=? AND s.parent_id IS NULL AND s.fork_session_id IS NULL
   AND s.revert IS NULL AND s.workspace_id IS NULL
 WINDOW w AS (PARTITION BY m.session_id ORDER BY m.seq,m.id)
)
SELECT m.session_id,m.turn,m.id,m.type,m.parent,m.time_created,
 CASE WHEN NOT coalesce(json_extract(m.data,'$.synthetic'),0)
       AND NOT coalesce(json_extract(m.data,'$.ignored'),0)
       AND json_extract(m.data,'$.error') IS NULL
 THEN CASE
    WHEN m.type='user' AND json_type(m.data,'$.text')='text'
     AND length(json_extract(m.data,'$.text'))<=1200
    THEN json_extract(m.data,'$.text')
    WHEN m.type='assistant' AND count(p.ordinal)=1
     AND json_extract(m.data,'$.finish')='stop'
     AND json_type(m.data,'$.time.completed')='integer'
     AND NOT coalesce(json_extract(m.data,'$.summary'),0)
    THEN max(CASE WHEN json_extract(p.data,'$.type')='text'
      AND json_type(p.data,'$.text')='text'
      AND NOT coalesce(json_extract(p.data,'$.synthetic'),0)
      AND NOT coalesce(json_extract(p.data,'$.ignored'),0)
      AND length(json_extract(p.data,'$.text'))<=?
      THEN json_extract(p.data,'$.text') END)
 END END
FROM messages m LEFT JOIN session_part p
 ON m.type='assistant' AND p.session_id=m.session_id AND p.message_id=m.id AND p.type='text'
WHERE m.type='user' OR (? AND m.type='assistant')
GROUP BY m.session_id,m.turn ORDER BY m.session_id,m.turn
"""

_V1 = {
    "session": {"id", "parent_id", "directory", "revert"},
    "message": {"id", "session_id", "time_created", "data"},
    "part": {"id", "session_id", "message_id", "data"},
}
_V2 = {
    "session_v2": _V1["session"] | {"fork_session_id", "workspace_id"},
    "session_message": _V1["message"] | {"type", "seq"},
    "session_part": {"ordinal", "session_id", "message_id", "type", "data"},
}


def supports(db, required):
    return all(
        columns <= {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for table, columns in required.items()
    )


def folders(db):
    """Separate dialogue sources from the legacy shell report reader."""
    legacy = set()
    if supports(db, {"session": {"id", "parent_id", "directory"}}):
        legacy.update(
            d
            for (d,) in db.execute(
                "SELECT DISTINCT directory FROM session WHERE parent_id IS NULL"
            )
        )
    all_dirs = legacy.copy()
    if supports(db, _V2):
        all_dirs.update(
            d
            for (d,) in db.execute(
                "SELECT DISTINCT directory FROM session_v2 WHERE parent_id IS NULL AND fork_session_id IS NULL AND workspace_id IS NULL AND revert IS NULL"
            )
        )
    return all_dirs, legacy


def sessions(path, project, *, dialogue=False, excerpts=False):
    """Emit a separate sequence per session. Hidden turns break adjacency."""
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        return
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
    ) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        params = (str(project), 65536 if excerpts else 1200, dialogue)
        for schema, query, namespace in [
            (_V1, _QUERY, "opencode"),
            (_V2, _V2_QUERY, "opencode-v2"),
        ]:
            if supports(db, schema):
                yield from _rows(db.execute(query, params), namespace)


def _rows(results, namespace):
    for session, group in groupby(results, key=lambda r: r[0]):
        key = digest([namespace, session])
        rows = []
        segment = 0
        last_user = None
        for _, turn, mid, role, parent, stamp, text in group:
            user = role == "user"
            if user:
                last_user = None
            if (
                not text
                or not text.strip()
                or type(stamp) is not int
                or not 0 <= stamp < 253402300800000
                or (not user and (not last_user or parent != last_user))
            ):
                segment += 1
                continue
            if user:
                last_user = mid
            rows.append(
                {
                    "subject": "local.user" if user else "local.assistant",
                    "source": {
                        "session": key,
                        "agent": "opencode",
                        "turn": turn,
                        "timestamp": stamp / 1000,
                    },
                    "state": {"text": text, "segment": segment},
                }
            )
        if rows:
            yield key, rows
