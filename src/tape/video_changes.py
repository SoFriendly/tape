"""Locate Bell Below state transitions independently of event names."""

import re
from dataclasses import asdict

from . import change_pages
from .recall import _RANKS, Answer, _rank

# Index order is part of the on-disk format. Zero means no matching transition.
FILTERS = change_pages.FILTERS + tuple(
    (field, kind) for field in change_pages.NUMERIC for kind in ("empty", "replenish")
)
SLOTS = {key: i for i, key in enumerate(FILTERS)}
# One bit per 64-turn group. Store possession first when space is tight.
GROUP = 64
SPAN_KEYS = tuple((path, True) for path in change_pages.ITEMS) + tuple(
    (path, False) for path in change_pages.PATHS
)
SPAN_SLOTS = {key: i for i, key in enumerate(SPAN_KEYS)}
MASK_SLOTS = {
    i: SPAN_SLOTS[path, kind != "any"]
    for i, (path, kind) in enumerate(FILTERS)
    if kind == "any" or (kind in ("empty", "replenish") and path in change_pages.ITEMS)
}
_ORDER = "|".join([*_RANKS, "last", r"[0-9,]+(?:st|nd|rd|th)"])
_LABELS = {
    "hp": "player.hp",
    "health": "player.hp",
    "hit points": "player.hp",
    "gold": "player.gold",
    "location": "player.location",
    "inventory": "inventory",
    "oath": "oath",
    "vault lock": "vault_open",
    "bell status": "bell_rung",
}


def project(state, values=None):
    try:
        values = change_pages.project(state, values=values)
        if any(type(values[k]) is not int for k in change_pages.NUMERIC):
            return None
        return tuple(values[k] for k in change_pages.PATHS)
    except (ValueError, KeyError, TypeError):
        return None


def changes(previous, current):
    for path, a, b in zip(change_pages.PATHS, previous, current, strict=True):
        if type(a) is type(b) and a == b:
            continue
        yield SLOTS[path, "any"]
        if path in change_pages.NUMERIC:
            yield SLOTS[path, "increase" if b > a else "decrease"]
            if a > 0 and b == 0:
                yield SLOTS[path, "empty"]
            elif a == 0 and b > 0:
                yield SLOTS[path, "replenish"]


def update(index, turn, state, values):
    if index.transitions is None:
        return
    current = project(state, values)
    if current is None or (turn and index.previous is None):
        index.transitions = None
    elif turn:
        for slot in changes(index.previous, current):
            first, _ = index.transitions[slot]
            index.transitions[slot] = (first or turn, turn)
            column = MASK_SLOTS.get(slot)
            if column is not None and column < len(index.masks):
                index.masks[column] |= 1 << (turn // GROUP)
    index.previous = current


def decode(data, turns):
    if not isinstance(data, list) or len(data) != len(FILTERS):
        raise ValueError("Invalid state change directory")
    result = []
    for item in data:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or any(type(i) is not int for i in item)
        ):
            raise ValueError("Invalid state change pair")
        first, last = item
        if item != [0, 0] and not 1 <= first <= last < turns:
            raise ValueError("Invalid state change bounds")
        result.append((first, last))
    return result


def _matches(a, b, kind):
    if kind == "any":
        return type(a) is not type(b) or a != b
    if type(a) is not int or type(b) is not int:
        raise ValueError("Invalid numeric value")
    if kind == "empty":
        return a > 0 and b == 0
    if kind == "replenish":
        return a == 0 and b > 0
    return b > a if kind == "increase" else b < a


def lookup(reader, field, change, occurrence=None, since=None, through=None):
    """The inclusive bounds refer to the turn after the change."""
    if (
        not isinstance(field, str)
        or not isinstance(change, str)
        or (field, change) not in SLOTS
        or not (
            occurrence in (None, "first", "last")
            or type(occurrence) is int
            and occurrence >= 1
        )
    ):
        raise ValueError("Invalid transition")
    size = len(reader.game.rows)
    lo = 0 if since is None else since
    hi = size - 1 if through is None else through
    if type(lo) is not int or type(hi) is not int or not 0 <= lo <= hi < size:
        return {"status": "unknown"}
    index = reader.directory
    positions = index.transitions if index else None
    turn = None
    if (
        positions is not None
        and lo <= 1
        and hi == size - 1
        and occurrence in (None, "first", "last", 1)
    ):
        first, last = positions[SLOTS[field, change]]
        if occurrence is None and first != last:
            return {"status": "ambiguous"}
        turn = last if occurrence == "last" else first
    else:
        rank = occurrence if type(occurrence) is int else 1
        reverse = occurrence == "last"
        turns = range(max(lo, 1), hi + 1)
        if reverse:
            turns = reversed(turns)
        adjacent = None
        for t in turns:
            if adjacent is None:
                adjacent = change_pages.value(
                    reader.game.recall(t if reverse else t - 1)[0], field
                )
            current = change_pages.value(
                reader.game.recall(t - 1 if reverse else t)[0], field
            )
            a, b = (current, adjacent) if reverse else (adjacent, current)
            adjacent = current
            if _matches(a, b, change):
                if occurrence is None and turn is not None:
                    return {"status": "ambiguous"}
                rank -= 1
                if rank == 0:
                    turn = t
                    if occurrence is not None:
                        break
    if not turn:
        return {"status": "unknown"}
    before = change_pages.value(reader.game.recall(turn - 1)[0], field)
    state, events = reader.game.recall(turn)
    after = change_pages.value(state, field)
    if not _matches(before, after, change):
        raise ValueError("Change directory disagrees with video")
    return {
        "status": "ok",
        "turn": turn,
        "field": field,
        "before": before,
        "value": after,
        "events": events,
    }


def parse(reader, question):
    text = question.strip().casefold().rstrip("?.!")
    match = re.fullmatch(
        rf"when did i (?:({_ORDER}) )?(run out of|stop carrying|start carrying|regain) (?:the |my |a |an )?(\w+)",
        text,
    )
    if match:
        rank, verb, label = match.groups()
        if verb == "regain" and label in ("hp", "health", "gold"):
            return None
        kind = "empty" if verb in ("run out of", "stop carrying") else "replenish"
    else:
        match = re.fullmatch(
            rf"when did (?:my |the )?(.+?) (?:({_ORDER}) )?(increase|decrease|change|drop to zero|reach zero)",
            text,
        )
        if not match:
            return None
        label, rank, verb = match.groups()
        kind = {"change": "any", "drop to zero": "empty", "reach zero": "empty"}.get(
            verb, verb
        )
        label = label.removesuffix(" count")
    occurrence = rank if rank in (None, "last") else _rank(rank)
    if rank and occurrence is None:
        return {}
    target = _LABELS.get(label)
    for item in reader.inventory_items:
        if label in (item, item + "s"):
            target = "inventory." + item
    for place in reader.locations:
        if label in ("items at the " + place, "items in the " + place):
            target = "world." + place
    if not target:
        return {}
    return {"field": "state." + target, "change": kind, "occurrence": occurrence}


def ask_change(reader, question):
    plan = parse(reader, question)
    if plan is None:
        return None
    try:
        result = reader.fact(**plan) if plan else {"status": "unknown"}
    except ValueError:
        result = {"status": "invalid"}
    answer = Answer(result["status"])
    if result["status"] == "ok":
        answer = Answer(
            "ok",
            result["turn"],
            result["field"] + ".change",
            {
                "before": result["before"],
                "after": result["value"],
                "events": result["events"],
            },
        )
    return {"answer": asdict(answer), "tokens": 0, "plan": plan}


def _boundary(reader, field, held, anchor, backward, through=None):
    """Check only groups that may contain a boundary, nearest first."""
    size = len(reader.game.rows)
    index = reader.directory
    column = SPAN_SLOTS[field, held]
    mask = None
    if index and index.transitions is not None and column < len(index.masks):
        mask = index.masks[column]
    lo, hi = (1, anchor) if backward else (anchor + 1, size - 1)
    if through is not None:
        hi = min(through, hi)
    if hi < lo:
        return None
    first, last = lo // GROUP, hi // GROUP
    groups = range(first, last + 1)
    if backward:
        groups = reversed(groups)
    for group in groups:
        if mask is not None and not mask & (1 << group):
            continue
        left = max(lo, group * GROUP)
        right = min(hi, (group + 1) * GROUP - 1)
        turns = range(left, right + 1)
        if backward:
            turns = reversed(turns)
        state, events = reader.game.recall(right if backward else left - 1)
        adjacent = change_pages.value(state, field)
        for t in turns:
            row = reader.game.recall(t - 1 if backward else t)
            current = change_pages.value(row[0], field)
            a, b = (current, adjacent) if backward else (adjacent, current)
            changed = ((a > 0) != (b > 0)) if held else _matches(a, b, "any")
            if changed:
                return {
                    "turn": t,
                    "before": a,
                    "value": b,
                    "events": events if backward else row[1],
                }
            adjacent = current
            events = row[1]
    return None


def interval(
    reader,
    field,
    mode,
    turn,
    action,
    change,
    occurrence,
    succeeded,
    offset,
    since,
    through,
):
    if (
        not isinstance(field, str)
        or field not in change_pages.PATHS_SET
        or (mode is not True and mode != "possession")
    ):
        raise ValueError("Invalid interval")
    held = mode == "possession"
    if held and field not in change_pages.ITEMS:
        raise ValueError("Expected an inventory item")
    if (
        sum(v is not None for v in (turn, action, change)) > 1
        or type(offset) is not int
        or (action is None and (succeeded is not None or offset))
        or (change is None and (since is not None or through is not None))
    ):
        raise ValueError("Conflicting interval selectors")
    if action is not None:
        if occurrence not in (None, "first", "last", "second") and not (
            type(occurrence) is int and occurrence > 0
        ):
            raise ValueError("Invalid occurrence")
        if action not in reader.actions or (
            succeeded is not None and type(succeeded) is not bool
        ):
            raise ValueError("Invalid action")
        plan = {
            "field": field,
            "which": occurrence if occurrence is not None else "unique",
            "terms": [action],
            "offset": offset,
        }
        if succeeded is not None:
            plan["succeeded"] = succeeded
        match = reader.lookup(plan)
        if match.status != "ok":
            return {"status": match.status}
        turn = match.turn
    elif change is not None:
        result = lookup(reader, field, change, occurrence, since, through)
        if result["status"] != "ok":
            return result
        turn = result["turn"]
    elif occurrence is not None:
        raise ValueError("Occurrence requires an action or change")
    size = len(reader.game.rows)
    if turn is None:
        turn = size - 1
    if type(turn) is not int or not 0 <= turn < size:
        return {"status": "unknown"}
    value = change_pages.value(reader.game.recall(turn)[0], field)
    # Consume the current picture first when the anchor starts a group.
    if turn % GROUP == 0:
        exited = _boundary(reader, field, held, turn, False)
        entered = _boundary(reader, field, held, turn, True)
    else:
        entered = _boundary(reader, field, held, turn, True)
        exited = _boundary(reader, field, held, turn, False)
    start = entered["turn"] if entered else 0
    end = exited["turn"] - 1 if exited else size - 1
    span = {
        "start": start,
        "end": end,
        "turns": end - start + 1,
        "ongoing": exited is None,
        "entered": entered,
        "exited": exited,
    }
    if held:
        span["held"] = value > 0
    return {"status": "ok", "field": field, "turn": turn, "value": value, "span": span}


def condition(reader, *, field, kind, since, through):
    """Bound the first uninterrupted run to the requested inclusive range."""
    held = kind != "unchanged"
    if (
        kind not in ("held", "absent", "unchanged")
        or not isinstance(field, str)
        or field not in (change_pages.ITEMS if held else change_pages.PATHS_SET)
        or type(since) is not int
        or type(through) is not int
        or not 0 <= since <= through < 2**63
    ):
        raise ValueError("Invalid condition or interval")
    if through >= len(reader.game.rows):
        return {"status": "unknown"}
    try:
        initial = change_pages.value(reader.game.recall(since)[0], field)
        boundary = _boundary(reader, field, held, since, False, through)
    except (TypeError, KeyError):
        return {"status": "unknown"}
    end = boundary["turn"] - 1 if boundary else through
    failure = end + 1 if boundary else None
    evidence = {"run": {"end": end}}
    if held:
        evidence["count_at_start"] = initial
        if (initial > 0) != (kind == "held"):
            failure = since
    return {
        "status": "ok",
        "field": field,
        "kind": kind,
        "since": since,
        "through": through,
        "decision": "allow" if failure is None else "refuse",
        "first_failure": failure,
        "evidence": evidence,
    }
