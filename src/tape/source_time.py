"""Shared ISO source-time bounds for approved and private conversation history."""

import math
import re
from datetime import UTC, datetime

_ISO = r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.][0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-5][0-9]))?"


def _point(as_of):
    if not isinstance(as_of, str) or not re.fullmatch(_ISO, as_of):
        raise ValueError("Expected YYYY-MM-DD or a timestamp with timezone")
    point = datetime.fromisoformat(as_of)
    return point


def inclusive_start(since):
    point = _point(since)
    return (
        point if point.tzinfo is not None else point.replace(tzinfo=UTC)
    ).timestamp()


def exclusive_before(as_of):
    """Translate an inclusive ISO cutoff to a strict upper bound on float timestamps."""
    point = _point(as_of)
    day = point.tzinfo is None
    if day:
        return point.replace(tzinfo=UTC).timestamp() + 86400
    return math.nextafter(point.timestamp(), math.inf)


def through(as_of):
    """Return a predicate over Unix seconds. Calendar days include all of UTC."""
    cutoff = exclusive_before(as_of)
    return lambda timestamp: timestamp < cutoff


def asks_as_of(text):
    return isinstance(text, str) and bool(
        re.search(r"\bas\s+of\b", text, re.IGNORECASE)
    )


def dated_question(text):
    """Only remove an unambiguous leading or trailing ISO cutoff."""
    if not asks_as_of(text):
        return text, ""
    if len(re.findall(r"\bas\s+of\b", text, re.IGNORECASE)) != 1:
        raise ValueError
    lead = re.fullmatch(r"(?i:as\s+of) (" + _ISO + r"),?\s+(.+)", text.strip())
    tail = re.fullmatch(r"(.+?)\s+(?i:as\s+of) (" + _ISO + r")[?.!]*", text.strip())
    if lead:
        question, stamp = lead[2], lead[1]
    elif tail:
        question, stamp = tail[1], tail[2]
    else:
        raise ValueError
    if re.search(_ISO, question):
        raise ValueError
    return question, stamp
