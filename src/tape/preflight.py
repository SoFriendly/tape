"""Recheck private evidence immediately before a host uses a queued result."""

import math
import time

from .peer import encode, identity, item
from .recorder import session


def latest(memory, subject):
    """Read only a unique newest observation. Caller holds the timeline lock."""
    stamp = index = None
    for i in range(len(memory)):
        meta = memory[i][0]
        if meta["tool"] != subject:
            continue
        when = meta["timestamp"]
        if stamp is None or when > stamp:
            index, stamp = i, when
        elif when == stamp:
            index = None
    if index is None:
        return None
    row = item(memory, index)
    identity(row)
    if row["source"]["timestamp"] != stamp:
        return None
    return index, row


def recheck(personal, hit, max_age, now):
    """Check the cited observation, independent of local append order or peer offsets."""
    now = time.time() if now is None else now
    if (
        any(type(n) not in (int, float) or not math.isfinite(n) for n in (now, max_age))
        or max_age <= 0
    ):
        raise ValueError("Provide a positive freshness window and a finite clock")
    if (
        not isinstance(hit, dict)
        or set(hit) != {"scope", "subject", "field", "value", "source", "observation"}
        or hit["scope"] != personal.scope
    ):
        raise ValueError("Expected evidence from this private scope")
    subject, field, source = hit["subject"], hit["field"], hit["source"]
    value = hit["value"]
    if (
        type(value) not in (int, float, str, bool)
        or not isinstance(field, str)
        or not field.strip()
    ):
        raise ValueError("Expected a named scalar")
    identity({"subject": subject, "state": {field: value}, "source": source})
    with session(personal.root, personal.timeline) as recorder:
        memory = recorder.memory
        current = latest(memory, subject)
        if current is None:
            return {"status": "unknown"}
        index, row = current
        # A receiver can have the same source at a different local observation number.
        original = None
        for i in range(len(memory)):
            meta = memory[i][0]
            if meta["tool"] == subject and meta["timestamp"] == source["timestamp"]:
                if original is not None:
                    return {"status": "unknown"}
                original = item(memory, i)
                if original["source"] != source or encode(
                    original["state"].get(field)
                ) != encode(value):
                    return {"status": "unknown"}
        if original is None:
            return {"status": "unknown"}
    timestamp = row["source"]["timestamp"]
    if timestamp > now:
        status = "clock_conflict"
    elif field not in row["state"] or row["state"][field] is None:
        status = "field_missing"
    elif row["source"] != source:
        status = "superseded"
    elif now - timestamp > max_age:
        status = "stale"
    else:
        status = "same_report"
    return {"status": status, "source": row["source"], "observation": index}
