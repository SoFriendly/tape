"""Opt-in reminders for action requests targeting a reported single-occupant location."""

import json
import math
import re
import sqlite3
import time
from contextlib import closing

from .peer import digest
from .preflight import latest
from .recorder import session
from .statements import _ACTION_VERBS, _PRIVATE, _SENSITIVE, _TOPIC, extract, record

_REQUEST = re.compile(
    r"(?:^|[.,!]\s+)(?:and\s+)?(?:(?:can|could|would) you |you can )?(?:please )?(?:actually )?"
    rf"(?:{_ACTION_VERBS})\b"
    r"(?: [\w-]+){0,6}? (?:via|through|over|on|to|at) (?:the |our |my )?",
    re.IGNORECASE,
)
_EXCLUDE = re.compile(
    r"\b(?:not|no|never|or|instead|unless|if|when|before|after|maybe|might|except|without|explain|example|document|write|report|how|why|whether|later|tomorrow|avoid|stop|cancel|non|will|wouldn|don|didn|can['’]t)\b",
    re.IGNORECASE,
)


def target(text, locations):
    if (
        not isinstance(text, str)
        or not text.isprintable()
        or not 1 <= len(text) <= 450
        or _EXCLUDE.search(text)
        or _PRIVATE.search(text)
        or _SENSITIVE.search(text)
    ):
        return None
    starts = list(_REQUEST.finditer(text.strip()))
    if len(starts) != 1:
        return None
    places = []
    for name in locations:
        if not isinstance(name, str) or not re.fullmatch(_TOPIC, name):
            raise ValueError("Expected a short location name")
        for match in re.finditer(
            r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", text.strip(), re.IGNORECASE
        ):
            places.append((name, match))
    if len(places) != 1 or places[0][1].start() != starts[0].end():
        return None
    name, match = places[0]
    if not re.match(
        r"(?:$|[.!?]| and )", text.strip()[match.end() :], re.IGNORECASE
    ) or extract(text, locations):
        return None
    resolved = record("occupant", name, None)
    return resolved[0] if resolved else None


def _first_notice(personal, consumer, subject, source):
    # Private host-local delivery log. Never add prompts or receipts to a synced tape.
    key = digest([personal.scope, consumer, subject, source])
    with closing(sqlite3.connect(personal.root / "location-notices.sqlite3")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS notices(key TEXT UNIQUE)")
        added = db.execute("INSERT OR IGNORE INTO notices VALUES (?)", (key,)).rowcount
        if added:
            db.execute(
                "DELETE FROM notices WHERE rowid <= (SELECT max(rowid)-4096 FROM notices)"
            )
        return bool(added)


def reminder(personal, text, locations, max_age, *, now=None, consumer=None):
    """Only surface uncertainty. Never send a device name or authorize an action."""
    if max_age is None:
        return ""
    if type(max_age) is not int or not 1 <= max_age <= 31536000:
        raise ValueError("Expected a positive whole number of seconds up to one year")
    subject = target(text, locations)
    if not subject:
        return ""
    now = time.time() if now is None else now
    if type(now) not in (int, float) or not math.isfinite(now):
        raise ValueError("Invalid request time")
    with session(personal.root, personal.timeline) as recorder:
        result = latest(recorder.memory, subject)
        if result is None:
            return ""
        index, row = result
    stamp = row["source"]["timestamp"]
    if stamp > now:
        return ""
    if row["state"] == {}:
        reason = "unresolved"
    elif (
        set(row["state"]) == {"occupant"}
        and isinstance(row["state"]["occupant"], str)
        and now - stamp > max_age
    ):
        reason = "stale"
    else:
        return ""
    if consumer is not None and not _first_notice(
        personal, consumer, subject, row["source"]
    ):
        return ""
    data = {
        "subject": subject,
        "reason": reason,
        "source": row["source"],
        "observation": index,
        "max_age_seconds": max_age,
    }
    return (
        "Private location history cannot confirm the current target. Verify it live before acting. Historical data only. "
        + json.dumps(data, separators=(",", ":"))
    )
