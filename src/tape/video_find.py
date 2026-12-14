"""Exact same-event predicates over recorded JSON, with optional group pruning."""

import json
import math
import re
from dataclasses import asdict

from .recall import Answer
from .video_changes import GROUP
from .video_report import _fields, project_row
from .video_signatures import STANDARD, candidates

_PATH = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_REQUEST = re.compile(
    r"(?:(?P<count>how many events)|(?:(?:show(?: me)?|find|when was)|(?P<label>.+?) (?:at|during)) "
    r"(?:the )?(?:(?P<which>first|second|last) )?event) where (?P<criteria>.+)",
    re.IGNORECASE,
)


def _valid(value):
    return (
        value is None
        or type(value) in (str, int, bool)
        or (type(value) is float and math.isfinite(value))
    )


def _criteria(text):
    decoder = json.JSONDecoder()
    result = {}
    while True:
        match = re.match(r"([\w.]+)\s*=\s*", text)
        if not match or match[1] in result:
            raise ValueError("Expected distinct fields")
        value, end = decoder.raw_decode(text, match.end())
        result[match[1]] = value
        tail = text[end:].strip()
        if tail in ("", "?", ".", "!"):
            return result
        join = re.match(r"and\s+", tail, re.IGNORECASE)
        if not join:
            raise ValueError("Unexpected filter")
        text = tail[join.end() :]


def _matches(event, conditions):
    for parts, expected in conditions:
        value = event
        for key in parts:
            if not isinstance(value, dict) or key not in value:
                return False
            value = value[key]
        if type(value) is not type(expected) or value != expected:
            return False
    return True


def _turns(size, mask, reverse):
    groups = range((size + GROUP - 1) // GROUP)
    for g in reversed(groups) if reverse else groups:
        if mask is not None and not (mask >> g) & 1:
            continue
        batch = range(g * GROUP, min(size, (g + 1) * GROUP))
        yield from reversed(batch) if reverse else batch


def find_event(reader, where, which="unique"):
    if (
        not isinstance(where, dict)
        or not where
        or which not in ("unique", "first", "last", "second", "count")
        or any(
            not isinstance(k, str) or not _PATH.fullmatch(k) or not _valid(v)
            for k, v in where.items()
        )
    ):
        return Answer("invalid")
    conditions = [(key.split("."), value) for key, value in where.items()]
    size = len(reader.game.rows)
    directory = reader.directory
    mask = turns = None
    if (
        directory is not None
        and directory.turns == size
        and any(parts[0] not in STANDARD for parts, _ in conditions)
    ):
        mask = directory.extra_groups
        turns = directory.extra_turns
        if turns is None and directory.signatures is not None:
            turns = candidates(directory.signatures, where)
    found = None
    count = 0
    reverse = which == "last"
    batch = getattr(reader.game, "recall_many", None)
    if turns is not None and which in ("unique", "count") and batch:
        # Both selectors can require the whole sparse list. It has at most
        # 64 entries. Leave rank searches lazy for early exit.
        pairs = zip(turns, batch(turns), strict=True)
    else:
        if turns is None:
            turns = _turns(size, mask, reverse)
        elif reverse:
            turns = reversed(turns)
        pairs = ((t, reader.game.recall(t)) for t in turns)
    for t, (_, events) in pairs:
        indices = range(len(events))
        for pos in reversed(indices) if reverse else indices:
            if not _matches(events[pos], conditions):
                continue
            count += 1
            if which == "count":
                continue
            if which == "unique" and found is not None:
                return Answer("ambiguous")
            found = Answer("ok", t, "event", events[pos], t, pos)
            if which in ("first", "last") or (which == "second" and count == 2):
                return found
    if which == "count":
        return Answer("ok", field="event.count", value=count)
    if which == "unique" and found is not None:
        return found
    return Answer("unknown")


def ask_find(reader, question, model):
    match = _REQUEST.fullmatch(question.strip())
    if not match:
        return None

    def reply(answer, plan=None, tokens=0):
        return {"answer": asdict(answer), "plan": plan, "tokens": tokens}

    try:
        criteria = _criteria(match["criteria"])
    except ValueError:
        return reply(Answer("invalid"))
    which = "count" if match["count"] else (match["which"] or "unique").lower()
    plan = {"where": criteria, "which": which}
    answer = find_event(reader, criteria, which)
    label = match["label"]
    if not label or answer.status != "ok":
        return reply(answer, plan)
    if re.search(
        r"\b(?:before|after|since|until|when|if|between|compare|versus|average|total|difference|change[ds]?|now|current|or)\b",
        label,
        re.IGNORECASE,
    ):
        return reply(Answer("invalid"), plan)
    paths, tokens = _fields(reader, label, model)
    if not paths or len(set(paths)) != len(paths) or "" in paths:
        return reply(Answer("invalid"), plan, tokens)
    plan["fields"] = paths
    return reply(
        project_row(
            reader, answer.turn, reader.game.recall(answer.turn), paths, answer.event
        ),
        plan,
        tokens,
    )
