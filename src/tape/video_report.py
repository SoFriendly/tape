"""Project the same fields from a list of recorded turns without model transcription."""

import re
from dataclasses import asdict

from .campaign import dump
from .recall import _EVENT_FIELDS, _TURN_FIELDS, Answer, _query_json, is_count_question

_NUMBER = r"#?(?:[0-9]{1,18}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,5})"
_SEPARATOR = r"(?:,\s+(?:and\s+)?|\s+and\s+)"
_WHOLE = {
    "full state": "state",
    "complete state": "state",
    "player state": "state.player",
    "world state": "state.world",
    "all events": "events",
    "what happened": "events",
    "every event": "events",
    "first event": "events.1",
    "second event": "events.2",
    "last event": "events.last",
}
_LABELS = {
    **_WHOLE,
    "hp": "state.player.hp",
    "health": "state.player.hp",
    "gold": "state.player.gold",
    "location": "state.player.location",
    "inventory": "state.inventory",
    "full inventory": "state.inventory",
    "player input": "event.player",
    "exact player input": "event.player",
    "action": "event.action",
    "command": "event.action",
    "action success": "event.succeeded",
    "outcome": "event.outcome",
}


def _labels(phrase):
    text = re.sub(
        r"^(?:what (?:was|were)|show(?: me)?|give me|list) ", "", phrase.casefold()
    )
    return [
        s.removeprefix("my ").removeprefix("the ").strip()
        for s in re.split(_SEPARATOR, text)
    ]


def _fields(reader, phrase, model):
    target = reader._inventory_target(phrase, exact=True)
    if target is not None:
        return [target], 0
    for path, pattern in _TURN_FIELDS.items():
        if re.fullmatch(pattern, phrase, re.IGNORECASE):
            return [path], 0
    labels = _labels(phrase)
    names = []
    unknown = []
    for label in labels:
        if not label:
            return [], 0
        name = _LABELS.get(label)
        if event := re.fullmatch(r"event #?([1-9][0-9]{0,17})", label):
            name = "events." + event[1]
        elif re.search(r"\bevents?\b", label) and name is None:
            # Never let the model silently discard a qualifier on a list.
            return [], 0
        location = re.fullmatch(
            r"(?:what |which )?(?:items|things|objects) (?:were )?(?:in|at) (?:the )?(\w+)",
            label,
        )
        if location:
            name = "state.world." + location[1]
        if name is None:
            unknown.append(label)
        names.append(name)
    if not unknown:
        return names, 0
    reader.refresh()
    # Only the requested labels and available field names enter the prompt.
    raw, tokens = model(
        "Select one matching column per label, in order. Return only a JSON array of exact column names. Use UNKNOWN for absent, ambiguous or computed fields. "
        + _EVENT_FIELDS
        + "event.succeeded is a boolean.\nColumns "
        + dump(sorted(reader.paths))
        + "\nLabels "
        + dump(unknown)
    )
    try:
        selected = _query_json(raw)
    except ValueError:
        return [], tokens
    if (
        not isinstance(selected, list)
        or len(selected) != len(unknown)
        or any(
            not isinstance(p, str)
            or p not in reader.paths
            or p in ("state", "state.player", "state.world")
            for p in selected
        )
    ):
        return [], tokens
    choices = iter(selected)
    return [name if name else next(choices) for name in names], tokens


def project_row(reader, t, row, paths, event_id=None):
    needs_event = any(p.startswith("event.") for p in paths)
    state, events = row
    if needs_event and event_id is None and len(events) != 1:
        return Answer("ambiguous" if events else "unknown")
    result = {"turn": t}
    for path in paths:
        if path == "events":
            result[path] = events
            continue
        if path.startswith("events."):
            ordinal = path.split(".", 1)[1]
            index = len(events) if ordinal == "last" else int(ordinal)
            if not 1 <= index <= len(events):
                return Answer("unknown")
            result[path] = events[index - 1]
            continue
        if path == "state":
            result[path] = state
            continue
        if path in ("state.inventory", "state.player", "state.world"):
            key = path.split(".", 1)[1]
            if key not in state:
                return Answer("unknown")
            result[path] = state[key]
            continue
        hit = reader._resolve_row(
            row,
            t,
            path,
            t if needs_event else None,
            (event_id or 0) if needs_event else None,
        )
        if hit.status != "ok":
            return Answer(hit.status)
        result[path] = hit.value
    return Answer("ok", t, "turns", [result], t, event_id)


def _project(reader, turns, paths):
    # Visit each picture group once. Restore the original order, including repetitions.
    values = {}
    selected = sorted(set(turns))
    batch = getattr(reader.game, "recall_many", None)
    rows = batch(selected) if batch else map(reader.game.recall, selected)
    for t, row in zip(selected, rows, strict=True):
        answer = project_row(reader, t, row, paths)
        if answer.status != "ok":
            return answer
        values[t] = answer.value[0]
    return Answer("ok", field="turns", value=[values[t] for t in turns])


def ask_turns(reader, question, model):
    """Recognize explicit turn lists and single-turn requests for full records."""
    match = re.fullmatch(
        r"(.+?) (?:on|at) (?:turn|tick)(s?) (.+?)[?.!]?",
        question.strip(),
        re.IGNORECASE,
    )
    if not match or is_count_question(question):
        return None
    phrase, plural, numbers = match.groups()
    if not plural and not any(
        label in _WHOLE or re.search(r"\bevents?\b", label) for label in _labels(phrase)
    ):
        return None

    def reply(answer, plan=None, tokens=0):
        return {"answer": asdict(answer), "plan": plan, "tokens": tokens}

    syntax = rf"{_NUMBER}(?:{_SEPARATOR}{_NUMBER})+" if plural else _NUMBER
    if not re.fullmatch(syntax, numbers, re.IGNORECASE) or re.search(
        r"\b(?:turns?|ticks?|before|after|since|until|when|if|between|compare|versus|average|total|difference|change[ds]?|now|current|or)\b",
        phrase,
        re.IGNORECASE,
    ):
        return reply(Answer("invalid"))
    turns = [
        int(n.removeprefix("#").replace(",", ""))
        for n in re.split(_SEPARATOR, numbers, flags=re.IGNORECASE)
    ]
    if max(turns) >= len(reader.game.rows):
        return reply(Answer("unknown"))
    paths, tokens = _fields(reader, phrase, model)
    if not paths or len(set(paths)) != len(paths):
        return reply(Answer("invalid"), tokens=tokens)
    if "" in paths:
        return reply(Answer("unknown"), tokens=tokens)
    plan = {"turns": turns, "fields": paths}
    return reply(_project(reader, turns, paths), plan, tokens)
