"""Answer point-in-time questions using only observations available by that turn."""

import re

from .dm import qwen
from .recall import _RANKS, _rank, action_tool, is_count_question


def sighting(reader, x, y, turn, mode):
    """A missing observation says nothing about the contents of a cell."""
    if mode not in ("exact", "last"):
        raise ValueError("Expected exact or last")
    if getattr(reader, "layout", (1, 1)) != (1, 1):
        if mode == "exact":
            reports = reader.reports_at(x, y, turn)
        else:
            latest = reader.last_reports(x, y, at_or_before=turn)
            if latest is None:
                return None
            turn, reports = latest
        if not reports:
            return None
        return {
            "turn": turn,
            "reports": [
                {"row": r, "column": c, "label": v} for (r, c), v in reports.items()
            ],
        }
    hit = (
        reader.observed_at(x, y, turn)
        if mode == "exact"
        else reader.last_seen(x, y, at_or_before=turn)
    )
    if hit is None:
        return None
    return {"turn": hit[0], "label": hit[1]}


def ask_map(reader, question, *, model=qwen):
    """One explicit (x,y) pair and one turn, or the latest turn by default."""
    points = re.findall(r"\(\s*(-?\d+)\s*,\s*(-?\d+)\s*\)", question)
    turns = re.findall(r"\b(?:turn|tick)\s+(\d+)\b", question, re.IGNORECASE)
    markers = re.findall(r"\b(?:turns?|ticks?)\b", question, re.IGNORECASE)
    if len(points) != 1 or len(turns) > 1 or len(turns) != len(markers):
        raise ValueError("Expected one coordinate and at most one turn")
    x, y = map(int, points[0])
    turn = int(turns[0]) if turns else len(reader) - 1
    if turn >= len(reader):
        raise IndexError(turn)
    prompt = (
        "Classify a map question. Reply with one word. "
        "exact = asks about the contents at a specific moment or now, including whether an old fact still holds. "
        "last = asks about the most recent sighting up to a cutoff, even if stale. "
        "unknown = other requests or ambiguous.\nQuestion: " + question
    )
    raw, cost = model(prompt)
    mode = raw.strip().lower()
    if mode not in ("exact", "last"):
        return {"mode": "unknown", "observation": None}, cost
    return {"mode": mode, "observation": sighting(reader, x, y, turn, mode)}, cost


_EVENT_RANK = re.compile(
    r"\b("
    + "|".join(_RANKS)
    + r"|[0-9][0-9,]*(?:st|nd|rd|th)|earliest|initial|last|latest|most recent(?:ly)?)\b"
)


def _event_selector(question):
    """One occurrence, optionally filtered by recorded success. Reject other scopes."""
    text = " ".join(question.casefold().replace("’", "'").split())
    if re.match(r"^(?:is|was|were|did|has|had|have|do|does|are)\b", text):
        return None
    if is_count_question(text) or re.search(
        r"\b(?:turns?|ticks?|before|after|since|until|between|except|without|while|"
        r"previous|next|penultimate|and|or|both|every|all|never|not|didn't|couldn't|"
        r"wasn't|weren't|neither|nor)\b",
        text,
    ):
        return None
    ranks = list(_EVENT_RANK.finditer(text))
    if len(ranks) > 1:
        return None
    which = "unique"
    if ranks:
        match = ranks[0]
        if re.search(
            r"(?:-|\b(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand) )$",
            text[: match.start()],
        ):
            return None
        word = match[0]
        if word in ("last", "latest", "most recent", "most recently"):
            which = "last"
        elif word in ("initial", "earliest"):
            which = "first"
        else:
            which = _rank(word)
            if which is None:
                return None
    success = re.search(r"\b(?:successful(?:ly)?|succeeded|managed to)\b", text)
    failure = re.search(r"\b(?:failed|unsuccessful(?:ly)?|failure)\b", text)
    if success and failure:
        return None
    selector = {"which": which}
    if success or failure:
        selector["succeeded"] = bool(success)
    return selector


def _literal_action(question, actions):
    """Match an explicit ranked command in a simple quotation request."""
    text = " ".join(question.casefold().split()).rstrip("?.!")
    rank = _EVENT_RANK.search(text)
    if rank is None or not re.fullmatch(
        r"(?:(?:quote|repeat|show(?: me)?|read(?: back)?) |"
        r"what (?:was|were) my (?:exact |original )?(?:words|command|input) (?:on|for) )?"
        r"(?:my|the) ",
        text[: rank.start()],
    ):
        return None
    suffix = text[rank.end() :].strip()
    matches = [
        action
        for action in actions
        if action.casefold() == suffix and action != "unknown"
    ]
    return matches[0] if len(matches) == 1 else None


def event_context(reader, grid, question, x, y, *, choose=None, include_event=False):
    """Resolve one action occurrence, then read its input, state and exact view.

    The caller supplies a journal and camera stream from the same campaign.
    No previous sighting is substituted when the cell is out of view.
    """
    result = _event_record(reader, grid, question, choose, include_event)
    if result["status"] == "ok":
        record = result["record"]
        record["observation"] = sighting(grid, x, y, record["turn"], "exact")
    return result


def _event_record(reader, grid, question, choose, include_event):
    from .fact_client import qwen_call

    if getattr(reader.game, "grid", None) is not None and reader.game.grid is not grid:
        raise ValueError("Use the matching journal grid")
    if (
        getattr(grid, "table", None) == "grid_blocks"
        and getattr(reader.game, "grid", None) is not grid
    ):
        raise ValueError("Use the matching grid journal")
    if len(reader.game.rows) != len(grid):
        raise ValueError("Journal and grid must cover the same turns")
    selector = _event_selector(question)
    if selector is None:
        return {"status": "invalid", "tokens": 0}
    size = len(reader.game.rows)
    tool = action_tool(reader.actions)
    # The model has no role in interpreting the index. Strip the rank and
    # outcome so it cannot mistake an improbable occurrence for a missing action.
    description = _EVENT_RANK.sub(" ", question.casefold())
    description = re.sub(
        r"\b(?:failed|successful(?:ly)?|unsuccessful(?:ly)?|succeeded|managed to)\b",
        " ",
        description,
    )
    task = (
        "Identify the attempted game command only. "
        + reader.command_guide
        + "\nPlayer request: "
        + " ".join(description.split())
    )
    classify = choose or qwen_call
    literal = _literal_action(question, reader.actions)
    if literal is None:
        name, args, tokens = classify([tool], task, force_single=True)
    else:
        name, args, tokens = tool.name, {"action": literal}, 0
    if (
        name == tool.name
        and args == {"action": "unknown"}
        and description != question.casefold()
    ):
        # Preserve temporal phrasing on a single retry for clipped noun phrases.
        name, args, extra = classify([tool], question, force_single=True)
        tokens += extra
    if (
        name != tool.name
        or not isinstance(args, dict)
        or set(args) != {"action"}
        or not isinstance(args["action"], str)
        or args["action"] == "unknown"
        or args["action"] not in reader.actions
    ):
        return {"status": "invalid", "tokens": tokens}
    if size != len(reader.game.rows) or size != len(grid):
        raise RuntimeError("Campaign advanced while selecting an event")
    plan = {"field": "event.player", "terms": [args["action"]], "offset": 0, **selector}
    hit = reader.lookup(plan)
    result = {"status": hit.status, "plan": plan, "tokens": tokens}
    if hit.status != "ok":
        return result
    state, events = reader.game.recall(hit.turn)
    event = events[hit.event]
    if event["action"] != args["action"] or (
        "succeeded" in plan and event.get("succeeded") is not plan["succeeded"]
    ):
        raise ValueError("Mismatched journal event")
    return result | {
        "record": {
            "turn": hit.turn,
            "player_text": hit.value,
            **({"event": event} if include_event else {}),
            "state": state,
        }
    }


def track_context(reader, question, *, choose=None, track_offset=0):
    """Resolve a named character at an exact turn or a single ranked event.

    The journal stores track frames and a name-to-slot map in state.track_ids.
    Only the action clause is sent for classification. An absent character has
    a known ID and a null observation. Unknown names return no record.
    """
    from .tracks import CAPACITY, entity_at

    match = re.fullmatch(
        r"where was ([\w-]+) (?:on turn ([0-9]{1,10})|when (.+?))[?.!]?",
        " ".join(question.split()),
        re.IGNORECASE,
    )
    if not match:
        return {"status": "invalid", "tokens": 0}
    name, turn, clause = match.groups()
    grid = reader.game.grid
    if turn is not None:
        t = int(turn)
        if t >= len(grid):
            return {"status": "missing", "tokens": 0}
        state, events = reader.game.recall(t)
        record = {"turn": t, "state": state, "events": events}
        result = {"status": "ok", "tokens": 0, "record": record}
    else:
        result = _event_record(reader, grid, clause, choose, True)
        if result["status"] != "ok":
            return result
        record = result["record"]
    ids = record["state"].get("track_ids")
    if (
        not isinstance(ids, dict)
        or any(
            type(slot) is not int or not 0 <= slot < CAPACITY for slot in ids.values()
        )
        or len(set(ids.values())) != len(ids)
    ):
        raise ValueError("Invalid track registry")
    matches = [key for key in ids if key.casefold() == name.casefold()]
    if len(matches) != 1:
        return {
            "status": "ambiguous" if matches else "unknown",
            "tokens": result["tokens"],
        }
    key = matches[0]
    hit = entity_at(grid, ids[key], record["turn"], offset=track_offset)
    record["name"] = key
    record["observation"] = (
        None if hit is None else dict(zip(("x", "y", "class"), hit, strict=True))
    )
    return result
