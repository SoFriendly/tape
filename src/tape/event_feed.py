"""Event-relative questions on a dedicated, unpruned shared timeline."""

import json
import re
from copy import deepcopy

from .dm import qwen

_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")


_ARGS = {"item", "dest", "npc", "offer", "location", "target"}


def argument_tag(argument):
    if not isinstance(argument, dict) or len(argument) != 1:
        raise ValueError("Expected a single action argument")
    key, value = next(iter(argument.items()))
    if key not in _ARGS or not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ValueError("Invalid action argument")
    prefix = f"arg:{key}:"
    return prefix, prefix + value


def event_tags(campaign, action, success):
    kind = action["type"]
    if not _NAME.fullmatch(campaign) or not _NAME.fullmatch(kind):
        raise ValueError("Invalid timeline or action name")
    concepts = [campaign, f"{campaign}:{kind}"]
    for key in sorted(_ARGS & action.keys()):
        value = action[key]
        if isinstance(value, str) and _NAME.fullmatch(value):
            concepts.append(argument_tag({key: value})[1])
    if success is not None:
        if type(success) is not bool:
            raise ValueError("Expected boolean outcome")
        concepts.append(f"{campaign}:{kind}:" + ("ok" if success else "fail"))
    return concepts


def entry(campaign, tick, before, after, action, outcome, *, success=None):
    """Produce one complete post-state plus enough information to undo this event."""
    concepts = event_tags(campaign, action, success)
    if before.keys() != after.keys():
        raise ValueError("Expected a fixed state schema")
    undo = {
        k: v
        for k, v in before.items()
        if json.dumps(v, allow_nan=False) != json.dumps(after[k], allow_nan=False)
    }
    return deepcopy(
        {
            "time_ms": tick,
            "concepts": concepts,
            "value": {
                "state": after,
                "undo": undo,
                "action": action,
                "outcome": outcome,
                **({"success": success} if success is not None else {}),
            },
        }
    )


def publish_event(port, token, *args, success=None):
    from .feed import connect

    with connect(port, token, "remember", entry(*args, success=success)) as response:
        return json.load(response)["id"]


def match_event(reader, campaign, author, kind, rank, *, success=None, argument=None):
    if not _NAME.fullmatch(campaign) or not _NAME.fullmatch(kind):
        raise ValueError("Invalid event request")
    if rank is not None and (type(rank) is not int or rank < 1):
        raise ValueError("Expected positive occurrence or latest")
    row = reader.recall_event(
        concept=f"{campaign}:{kind}",
        author=author,
        occurrence=rank,
        success=success,
        argument=argument,
    )
    data = row["value"]
    if (
        row["agent"] != author
        or (success is not None and data.get("success") is not success)
        or data["action"]["type"] != kind
        or (argument is not None and not argument.items() <= data["action"].items())
        or campaign not in row["concepts"]
    ):
        raise ValueError("Untrusted event")
    return row


def resolve(
    reader, campaign, author, kind, rank, field, side, *, success=None, argument=None
):
    if side not in ("before", "after"):
        raise ValueError("Invalid event request")
    row = match_event(
        reader, campaign, author, kind, rank, success=success, argument=argument
    )
    data = row["value"]
    value = data["state"][field]
    if side == "before":
        value = data["undo"].get(field, value)
    return {
        "id": row["id"],
        "tick": row["time_ms"],
        "action": data["action"],
        "outcome": data["outcome"],
        "side": side,
        "success": data.get("success"),
        "field": field,
        "value": value,
    }


_ANCHORS = (
    (r"(?P<value>.+?) (?:purchase|buy)", "buy", "item"),
    (r"(?:purchase of|buy|time i bought|attempt to buy) (?P<value>.+)", "buy", "item"),
    (
        r"(?:move to|trip to|attempt to enter|time i entered) (?P<value>.+)",
        "move",
        "dest",
    ),
    (r"(?:conversation with|talk with|time i spoke to) (?P<value>.+)", "talk", "npc"),
    (r"(?:use of|time i used) (?P<value>.+)", "use_item", "item"),
    (r"(?:pickup of|time i took) (?P<value>.+)", "take_item", "item"),
)


def _bind_argument(question, word, actions):
    """Bind an explicit entity before Qwen selects the requested state field."""
    prefix, anchor = re.split(r"\b" + word + r"\b", question.lower(), maxsplit=1)
    anchor = anchor.strip().removesuffix("?").strip()
    for pattern, kind, key in _ANCHORS:
        found = re.fullmatch(pattern, anchor)
        if not found:
            continue
        if kind not in actions:
            raise ValueError("Unavailable action")
        phrase = re.sub(r"^(the|a|an) ", "", found["value"])
        if re.search(r"\b(and|or|except|then|while|but|before|after)\b", phrase):
            raise ValueError("Expected one target")
        argument = {key: "_".join(phrase.split())}
        argument_tag(argument)
        return prefix + word + " " + kind + "?", kind, argument
    if (
        re.search(
            r"\b(purchase|buy|bought|move|conversation|talk|used|pickup)\b", anchor
        )
        and len(anchor.split()) > 1
    ):
        raise ValueError("Unsupported event qualifier")
    return question, None, None


def ask_event(reader, campaign, author, question, *, fields, actions, model=qwen):
    """One explicit first/last/ordinal action and one side of it."""
    sides = re.findall(r"\b(before|after)\b", question.lower())
    ranks = re.findall(
        r"\b(first|second|third|last|latest|[1-9][0-9]{0,8}(?:st|nd|rd|th))\b",
        question.lower(),
    )
    if len(sides) != 1 or len(ranks) != 1:
        raise ValueError("Specify one before/after and one occurrence")
    word = ranks[0]
    rank = (
        int(word[:-2])
        if word[0].isdigit()
        else {"first": 1, "second": 2, "third": 3}.get(word)
    )
    # Bind explicit outcomes outside the model so a filter cannot disappear in routing.
    qualifiers = re.findall(
        r"\b(successful|successfully|succeeded|failed|unsuccessful|blocked|denied|rejected)\b",
        question.lower(),
    )
    if len(qualifiers) > 1 or re.search(
        r"\b(not|never|except|excluding|without|didn't|wasn't|couldn't)\b",
        question.lower(),
    ):
        raise ValueError("Unsupported or ambiguous outcome")
    success = None
    if qualifiers:
        success = qualifiers[0] in {"successful", "successfully", "succeeded"}
        question = re.sub(
            r"\b" + qualifiers[0] + r"\b\s*", "", question, flags=re.IGNORECASE
        )
    question, bound, argument = _bind_argument(question, word, actions)
    # A complete literal query can be answered without an inference request.
    literal = re.fullmatch(
        r"(?:(?:which|what|how much|how many) )?([a-z][a-z0-9_]*)"
        r"(?: (?:was it|is it|did i have|do i have|remained))? "
        + sides[0]
        + r" (?:(?:the|my) )?"
        + word
        + r" ([a-z][a-z0-9_]*)[?]?",
        question.strip().lower(),
    )
    if literal and literal[1] in fields:
        kind = literal[2]
        if kind not in actions:
            kind = {
                "purchase": "buy",
                "agreement": "agree",
                "refusal": "refuse",
                "conversation": "talk",
                "nightfall": "night_falls",
            }.get(kind)
        if kind in actions:
            return resolve(
                reader,
                campaign,
                author,
                kind,
                rank,
                literal[1],
                sides[0],
                success=success,
                argument=argument,
            ), 0
    prompt = (
        "Select the state column being asked about and the event type anchoring it. "
        "Only unqualified occurrences of an action type are supported. "
        "Return exactly two space-separated names, column then action, or UNKNOWN if ambiguous or unavailable. "
        "Columns "
        + json.dumps(list(fields))
        + " Actions "
        + json.dumps(list(actions))
        + " Question "
        + json.dumps(question)
    )
    tokens = 0
    for _ in range(2):
        raw, used = model(prompt)
        tokens += used
        parts = raw.split()
        if raw.strip().upper() == "UNKNOWN":
            break
        if (
            len(parts) == 2
            and parts[0] in fields
            and parts[1] in actions
            and (bound is None or parts[1] == bound)
        ):
            return resolve(
                reader,
                campaign,
                author,
                parts[1],
                rank,
                parts[0],
                sides[0],
                success=success,
                argument=argument,
            ), tokens
        prompt += (
            " Use only the two literal schema names separated by one space or UNKNOWN."
        )
    raise ValueError("Unresolved event question")
