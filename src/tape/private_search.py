"""Owner-only discovery across currently indexed local conversations."""

import json
import sqlite3
from pathlib import Path

from . import (
    antigravity,
    catalog,
    feedback_queue,
    local_history,
    opencode_history,
    outcome_cues,
)
from .auto_recall import words
from .conversation_search import _STOP, search
from .peer import digest
from .source_time import dated_question, through


def _streams(home, user):
    projects = catalog.projects(home)
    cursor = home / "cursor.json"
    state = json.loads(cursor.read_bytes()) if cursor.is_file() else {}
    sessions = state.get("sessions", {})
    database = set(state.get("database_sessions", []))
    for agent, path, key in local_history._paths(user, sessions.keys() - database):
        routing = {projects[s]: s for s in sessions[key] if s in projects}
        if routing:
            yield local_history.observations(path, agent, routing, local_review=True)
    for key, scope, rows in antigravity.indexed(user, projects, sessions, home=home):
        if scope in sessions[key]:
            yield ((scope, row) for row in rows)
    for scope in {s for k in database for s in sessions.get(k, {}) if s in projects}:
        try:
            for key, rows in opencode_history.sessions(
                user / opencode_history.DB, Path(projects[scope])
            ):
                if key in database and scope in sessions.get(key, {}):
                    yield ((scope, row) for row in rows)
        except (OSError, ValueError, sqlite3.Error):
            continue


def _messages(stream, visible):
    turns = []
    for scope, row in stream:
        if row["subject"] != local_history.SUBJECT:
            continue
        if visible and not visible(row["source"]["timestamp"]):
            turns.append((None, None))
            continue
        entry = local_history.excerpt(row, True)
        if entry:
            entry["scope"] = scope
            if scope is not None:
                entry["review_key"] = digest([scope, entry["source"], entry["quote"]])
        segment = row.get("segment", row["state"].get("segment"))
        turns.append(((scope, segment) if segment is not None else None, entry))
    return turns


def _terms(text):
    return {w for w in words(text) if len(w) >= 3 and w not in _STOP}


def _earlier(hit, pool, mode="overlap"):
    """Only earlier visible messages from different sessions in the scoped pool."""
    src = hit["source"]
    terms = _terms(hit["quote"])
    if mode == "overlap" and len(terms) < 2:
        return []
    if mode not in ("overlap", "text", "recent"):
        raise ValueError
    eligible = []
    best = {}
    for entry, other in pool:
        old = entry["source"]
        identity = (old["agent"], old["session"])
        if (
            identity == (src["agent"], src["session"])
            or old["timestamp"] >= src["timestamp"]
        ):
            continue
        shared = terms & other
        if mode != "overlap":
            eligible.append(((old["timestamp"], entry["review_key"]), entry, shared))
            continue
        if len(shared) < 2:
            continue
        score = (
            len(shared) / len(terms | other),
            len(shared),
            old["timestamp"],
            entry["review_key"],
        )
        if identity not in best or score > best[identity][0]:
            best[identity] = (score, entry, shared)
    if mode == "overlap":
        selected = sorted(best.values(), key=lambda item: item[0], reverse=True)[:3]
    elif mode == "recent":
        selected = sorted(eligible, key=lambda item: item[0], reverse=True)[:3]
    else:
        eligible.sort(key=lambda item: item[0])
        docs = [(row["source"]["session"], row["quote"]) for _, row, _ in eligible]
        selected = [eligible[i] for i in search(docs, hit["quote"], limit=3)]
    return [
        {
            "source": row["source"],
            "quote": row["quote"],
            "review_key": row["review_key"],
            "shared": sorted(shared),
        }
        for _, row, shared in selected
    ]


def browse(
    home,
    query="",
    cue="",
    as_of="",
    offset=0,
    *,
    user=None,
    earlier=False,
    earlier_mode="overlap",
    unassigned=False,
):
    """Rank user messages globally. Only cue searches include earlier wording."""
    if (
        type(unassigned) is not bool
        or (unassigned and earlier)
        or type(earlier) is not bool
        or earlier_mode not in ("overlap", "text", "recent")
        or not isinstance(query, str)
        or len(query) > 1200
        or type(offset) is not int
        or offset < 0
        or cue
        not in (
            "",
            "decision",
            "preference",
            "experiment",
            "failure",
            "feedback",
            "attachment",
            *outcome_cues.KINDS,
        )
    ):
        raise ValueError
    query, inferred = dated_question(query.strip())
    if inferred and as_of not in ("", inferred):
        raise ValueError
    cutoff = inferred or as_of
    visible = through(cutoff) if cutoff != "" else None
    rows = []
    pools = {}
    user = user or Path.home()
    streams = antigravity.unassigned(user) if unassigned else _streams(home, user)
    for stream in streams:
        try:
            turns = _messages(stream, visible)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            continue
        prior = feedback_queue.context_before(turns) if cue else {}
        for _, entry in turns:
            if not entry:
                continue
            if earlier:
                pools.setdefault(entry["scope"], []).append(
                    (entry, _terms(entry["quote"]))
                )
            if cue:
                label = entry["label"]
                if (
                    label != cue
                    and not (cue == "experiment" and label == "trial")
                    and cue not in outcome_cues.evidence(entry["quote"])
                ):
                    continue
                entry["prior_user"] = prior.get(entry["source"]["turn"], [])
            rows.append(entry)
    rows.sort(
        key=lambda r: (
            r["source"]["timestamp"],
            r["source"]["session"],
            r["source"]["turn"],
            r["scope"],
        )
    )
    if query:
        docs = [
            (r["source"]["session"], feedback_queue.contextual_text(r)) for r in rows
        ]
        rows = [rows[i] for i in search(docs, query, limit=None)]
    else:
        rows.reverse()
    page = rows[offset : offset + 20]
    if earlier:
        for hit in page:
            hit["earlier_sessions"] = _earlier(hit, pools[hit["scope"]], earlier_mode)
    return {
        "as_of": cutoff,
        "total": len(rows),
        "projects": 0 if unassigned else len({r["scope"] for r in rows}),
        "rows": page,
    }
