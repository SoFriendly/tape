"""Apply a player-specified history condition before resolving a game action."""

import re
from typing import NamedTuple

from .campaign import dump
from .change_pages import PATHS_SET
from .dm import qwen
from .play import ACTIONS, INVENTORY_ITEMS, _resolve

USAGE = "Use /if held|absent ITEM START END then ACTION or /if unchanged state.FIELD START END then ACTION"


class ConditionSyntaxError(ValueError):
    """A player condition could not be parsed."""


def parse(text):
    match = re.fullmatch(
        r"/if (held|absent|unchanged) ([a-z_.]+) ([0-9]{1,18}) ([0-9]{1,18}) then (.+)",
        " ".join(text.casefold().split()),
    )
    if not match:
        raise ConditionSyntaxError(USAGE)
    kind, field, start, end, action = match.groups()
    if kind != "unchanged":
        if field not in INVENTORY_ITEMS:
            raise ConditionSyntaxError(USAGE)
        field = "state.inventory." + field
    if field not in PATHS_SET or action not in ACTIONS[:-1] or int(start) > int(end):
        raise ConditionSyntaxError(USAGE)
    return {
        "kind": kind,
        "field": field,
        "since": int(start),
        "through": int(end),
    }, action


def judge(rule, evidence, model=qwen):
    """Get the model's independent verdict. Never include raw player messages."""
    prompt = (
        "Reply with one word: allow, refuse or unknown. "
        "Check an inclusive interval. Without a run, endpoints alone mean unknown. "
        "A run starts at since and records continuous possession status or exact equality "
        "for unchanged. Refuse if run.end is less than through, even if the value later returns. "
        "For held also require count_at_start > 0. For absent require count_at_start = 0. "
        "For unchanged only compare run.end and through. Allow when all requirements hold.\nRule "
        + dump(rule)
        + "\nEvidence "
        + dump(evidence)
    )
    if rule["kind"] == "no_drop":
        prompt = (
            "Reply with one word: allow, refuse or unknown. Allow only when successful_drops is exactly zero. Refuse for a positive count. Missing evidence means unknown.\nRule "
            + dump(rule)
            + "\nEvidence "
            + dump(evidence)
        )
    reply, tokens = model(prompt)
    verdict = reply.strip().casefold()
    return (verdict if verdict in ("allow", "refuse", "unknown") else "invalid"), tokens


class ConditionalRequest(NamedTuple):
    action: str
    item: str
    which: str
    anchor: str
    kind: str

    def confirmation(self):
        test = (
            f"you held the {self.item} continuously"
            if self.kind == "held"
            else f"you never successfully dropped the {self.item}"
        )
        return f"Play '{self.action}' only if {test} since the {self.which} {self.anchor} pickup? [y/N] "


_CONNECTOR = r"(?:only if|if|provided(?: that)?|providing(?: that)?|as long as|assuming(?: that)?|on condition that|only after checking(?: that)?)"
_ITEM = r"(?:the |my )?(key|coin|bell)"


def natural_request(text):
    """Require a complete rule and a single known action in either clause order."""
    request = " ".join(text.casefold().replace("’", "'").split()).rstrip(".!?")
    negative = re.fullmatch(r"(?:do not|don't) (.+?),? unless (.+)", request)
    leading = re.fullmatch(_CONNECTOR + r" ([^,]+), (?:then )?(.+)", request)
    trailing = re.fullmatch(r"(.+?),? " + _CONNECTOR + r" (.+)", request)
    if negative:
        action, rule = negative.groups()
    elif leading:
        rule, action = leading.groups()
    elif trailing:
        action, rule = trailing.groups()
    else:
        raise ConditionSyntaxError(USAGE)
    action = action.removeprefix("please ")
    action = {
        "unlock the vault": "unlock",
        "open the vault": "unlock",
        "ring the bell": "ring",
        "drink a potion": "drink",
    }.get(action, action)
    if action not in ACTIONS[:-1]:
        raise ConditionSyntaxError(USAGE)
    clause = re.fullmatch(
        r"(.+?) (?:ever )?since i (first|last) (?:picked it up|picked up "
        + _ITEM
        + r"|took (?:it|"
        + _ITEM
        + r"))",
        rule,
    )
    if not clause:
        raise ConditionSyntaxError(USAGE)
    test, which, picked, took = clause.groups()
    held = re.fullmatch(
        r"(?:i have|i've|i) (?:always |continuously )?(?:held|carried|kept) "
        + _ITEM
        + r"(?: continuously| the whole time| without interruption)?",
        test,
    )
    never = re.fullmatch(
        r"(?:i have never|i've never|i haven't|i have not|i never) (?:successfully )?dropped "
        + _ITEM,
        test,
    )
    if held:
        kind, item = "held", held[1]
    elif never:
        kind, item = "no_drop", never[1]
    else:
        raise ConditionSyntaxError(USAGE)
    return ConditionalRequest(action, item, which, picked or took or item, kind)


def _no_drop(reader, field, kind, since, through):
    """Only successful drops count. Consuming an item is a different event."""
    action = "drop " + field.rsplit(".", 1)[1]
    drops = reader.count(action, since=since, through=through, succeeded=True)
    if drops.status != "ok":
        return {"status": "unknown"}
    failure = None
    if drops.value:
        prior = (
            reader.count(action, since=0, through=since - 1, succeeded=True)
            if since
            else None
        )
        if prior and prior.status != "ok":
            return {"status": "unknown"}
        hit = reader.ordinal_match(action, (prior.value if prior else 0) + 1, True)
        if not hit or not since <= hit[0] <= through:
            return {"status": "unknown"}
        failure, pos = hit
        events = reader.game.recall(failure)[1]
        if (
            not 0 <= pos < len(events)
            or not isinstance(events[pos], dict)
            or events[pos].get("action") != action
            or events[pos].get("succeeded") is not True
        ):
            return {"status": "unknown"}
    return {
        "status": "ok",
        "kind": kind,
        "field": field,
        "since": since,
        "through": through,
        "decision": "allow" if failure is None else "refuse",
        "first_failure": failure,
        "evidence": {"successful_drops": drops.value},
    }


def conditional_play(game, text, *, model=qwen, reader=None):
    """Resolve an inclusive history rule and record the adjudicated attempt."""
    if getattr(getattr(game, "tape", None), "read_only", False):
        raise PermissionError("Read-only campaign")
    if reader is None:
        reader = getattr(game, "reader", None)
        if not hasattr(reader, "condition"):
            from .video_events import VideoReader

            reader = VideoReader(game, ACTIONS[:-1], inventory_items=INVENTORY_ITEMS)
    if reader.game is not game:
        raise ValueError("Condition reader belongs to another game")
    head = len(game)
    source = None
    if text.strip().casefold().startswith("/if"):
        rule, action = parse(text)
    else:
        action, item, which, anchor, kind = natural_request(text)
        command = "take " + anchor
        field = "state.inventory." + item
        hit = reader.lookup(
            {
                "field": field,
                "terms": [command],
                "which": which,
                "succeeded": True,
                "offset": 0,
            }
        )
        if hit.status != "ok" or hit.event is None:
            return {"status": "unknown"}
        events = game.recall(hit.turn)[1]
        if len(events) != 1 or hit.event != 0:
            return {"status": "unknown"}
        event = events[hit.event]
        if (
            not isinstance(event, dict)
            or event.get("action") != command
            or event.get("succeeded") is not True
        ):
            return {"status": "unknown"}
        source = {
            "turn": hit.turn,
            "event": hit.event,
            "action": command,
            "which": which,
        }
        rule = {"field": field, "kind": kind, "since": hit.turn, "through": head - 1}
    audit = (
        _no_drop(reader, **rule)
        if rule["kind"] == "no_drop"
        else reader.condition(**rule)
    )
    if audit.pop("status") != "ok":
        return {"status": "unknown"}
    failure = audit["first_failure"]
    proposed, tokens = judge(rule, audit["evidence"], model)
    audit["model"] = proposed
    if len(game) != head:
        raise RuntimeError("Campaign changed while checking the condition")
    state = game.recall(head - 1)[0]
    if failure is None:
        state, ok, outcome = _resolve(state, action)
    else:
        ok = False
        outcome = f"Condition failed at turn {failure}. Action skipped."
    event = {
        "player": text,
        "action": action,
        "succeeded": ok,
        "outcome": outcome,
        "condition": audit,
    }
    if source is not None:
        audit["source"] = source
    game.record(state, [event])
    return {"status": "ok", "turn": head, "event": event, "tokens": tokens}
