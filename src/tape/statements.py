"""Opt-in, conservative quote extraction. No inferred outcomes or generated explanations."""

import re

from .auto_recall import _SENSITIVE, words

# Limit to explicit, bounded statements in a human message. Never interpret agent replies.
_CONFIDENTIAL = re.compile(
    r"(?i)@|\b(?:keychain|passcode|account|address|phone|bearer|token|password|secret|otp)\b|[\w+-]{32,}|\d{7,}"
)
_PRIVATE = re.compile(_CONFIDENTIAL.pattern + r"|https?://|[/\\]|[<>\x60{}]")
_HEDGE = re.compile(
    r"(?i)\b(?:if|maybe|probably|possibly|guess|might|perhaps|assume|seems?|think|unless)\b"
)
_TOPIC = r"[\w-]+(?: [\w-]+){0,4}"
_START = r"(?:(?:actually|correction|update|ok|confirmed)[:,]? )*"
_FORMS = [
    (
        "preference",
        r"I (?:now |still )?prefer (?P<value>.+?) for (?P<topic>" + _TOPIC + r")",
    ),
    ("preference", r"my (?P<topic>" + _TOPIC + r") preference is (?P<value>.+)"),
    (
        "decision",
        r"(?:we|I) (?:decided on|chose|selected) (?P<value>.+?) for (?P<topic>"
        + _TOPIC
        + r")",
    ),
    (
        "decision",
        r"(?:our |the )?decision for (?P<topic>" + _TOPIC + r") is (?P<value>.+)",
    ),
    (
        "trial",
        r"(?:we|I) tried (?P<value>.+?) for (?P<topic>"
        + _TOPIC
        + r") and it (?:failed|worked|didn['’]?t work)(?: because .+)?",
    ),
    (
        "trial",
        r"(?:the )?(?P<topic>"
        + _TOPIC
        + r") trial (?:failed|worked|passed)(?: because .+)?",
    ),
]
_UNCLEAR = re.compile(
    r"(?i)^(?:(?:it|its|it['’]s|this|that|those|these|something|one|another|device|unit|same|other|mine|ours|they|we|i)\b|a |an |the )"
)


def normalize(topic):
    return "_".join(words(topic))


def record(kind, topic, quote):
    topic = re.sub(r"(?i)^(?:the |a |an )", "", topic)
    if re.search(r"(?i)\b(and|or|not|but|instead|except|never|until)\b", topic):
        return None
    label = normalize(topic)
    if not label or not label.isascii() or len(label) > 42 or _UNCLEAR.match(topic):
        return None
    return "statement." + kind + "." + label, ({kind: quote} if quote else {})


_ACTION_VERBS = (
    "flash|deploy|install|run|test|start|send|check|launch|update|upload|execute"
)


def location(text, place):
    if not re.fullmatch(_TOPIC, place):
        raise ValueError("Expected a short location name")
    # A named location is a host-declared, single-occupant slot.
    dest = r"(?:the |our )?" + re.escape(place)
    match = re.match(
        _START + r"(?:(?:I put |I placed |there['’]s |there is )?(?:the |an? |my )?)"
        r"(?P<entity>"
        + _TOPIC
        + r"?)(?: is| now| back)? (?:on|in|attached to|connected to) "
        + dest
        + r"(?: now)?(?: with [\w-]+)?(?=[.!]?\Z|[.!] | and | to test | just )",
        text,
        re.IGNORECASE,
    )
    if match:
        entity = match["entity"]
        if re.search(
            rf"\b(?:{_ACTION_VERBS}|and|but|or|switch|move|put|place|try|look|go|use|build|set|keep|working|work|let|see|appears?|shows?|showing|only|please|do|don|can|could|failed|failure|error|running|runs|fails|nothing|everything)\b",
            entity,
            re.IGNORECASE,
        ):
            return None
        if (
            _UNCLEAR.match(entity)
            or _HEDGE.search(text)
            or re.search(
                r"\b(?:not|no|will|was|be|should|is|put|any|removed|off)\b",
                entity,
                re.IGNORECASE,
            )
        ):
            return record("occupant", place, None)
        return record("occupant", place, match[0])
    if re.search(
        r"(?i)\b(?:plugged into|connected to|attached to) (?:[\w-]+ ){0,2}"
        + re.escape(place)
        + r"\b",
        text,
    ):
        return record("occupant", place, None)
    if re.search(r"\b" + dest + r"\b", text, re.IGNORECASE) and re.search(
        r"\b(?:removed|unplugged|swapped|disconnected|empty|replaced|no longer|moved|nothing)\b",
        text,
        re.IGNORECASE,
    ):
        return record("occupant", place, None)
    return None


def extract(text, locations=()):
    if (
        not isinstance(text, str)
        or not text.isprintable()
        or len(text) > 450
        or _SENSITIVE.search(text)
        or _PRIVATE.search(text)
    ):
        return None
    text = text.strip()
    if not text:
        return None
    hits = []
    for sentence in re.split(r"(?<=[.!?]) +", text):
        if "?" in sentence:
            continue
        hits.extend(x for place in locations if (x := location(sentence, place)))
    if hits:
        return hits[0] if len(hits) == 1 else None
    if "?" in text:
        return None
    for kind, form in _FORMS:
        m = re.fullmatch(_START + form + r"[.!]?", text, re.IGNORECASE)
        if m:
            value = m.groupdict().get("value", "")
            uncertain = (
                re.search(
                    r"[.!]\s|[;:]", re.sub(r"(?i)^" + _START, "", text).rstrip(".!")
                )
                or _HEDGE.search(text)
                or re.search(
                    r"\b(?:not|instead|but|or|no longer)\b", value, re.IGNORECASE
                )
            )
            return record(kind, m["topic"], None if uncertain else text)
    # Explicit withdrawals invalidate a prior quote without inventing a replacement.
    m = re.fullmatch(
        _START
        + r"(?:I no longer prefer .+? for |forget my preference for )("
        + _TOPIC
        + r")[.!]?",
        text,
        re.IGNORECASE,
    )
    if m:
        return record("preference", m[1], None)
    m = re.fullmatch(
        _START
        + r"(?:we reversed|we withdrew|I cancelled) (?:the |our )?decision for ("
        + _TOPIC
        + r")[.!]?",
        text,
        re.IGNORECASE,
    )
    if m:
        return record("decision", m[1], None)
    # Local decision-head fallback for natural-language statements outside rigid templates.
    from . import classifier

    if not _HEDGE.search(text) and classifier.available():
        pred = classifier.predict("statement", text)
        if pred and pred[0] in ("preference", "decision", "trial") and pred[1] >= 0.70:
            topic_match = re.search(
                r"\b(?:for|on|about) (?:the |our |my )?(" + _TOPIC + r")[.!]?$",
                text,
                re.IGNORECASE,
            )
            if topic_match:
                return record(pred[0], topic_match[1], text)
    return None


def selector(subject, tokens):
    parts = subject.split(".", 2)
    if len(parts) != 3 or parts[0] != "statement":
        return None
    _, field, topic = parts
    cues = {
        "preference": {"prefer", "preference", "preferred"},
        "decision": {
            "decision",
            "decide",
            "chosen",
            "choose",
            "chose",
            "selected",
            "decided",
        },
        "trial": {"trial", "tried", "try", "experiment"},
        "occupant": {"on", "in", "occupant", "attached", "connected"},
    }
    if field not in cues:
        return None
    requested = set(tokens)
    filler = {
        "what",
        "which",
        "did",
        "do",
        "we",
        "is",
        "was",
        "the",
        "to",
        "my",
        "i",
        "for",
        "last",
        "latest",
        "reported",
        "our",
        "please",
        "show",
        "me",
        "about",
        "device",
        "who",
        "currently",
        "now",
        "recall",
        "remind",
        "result",
        "a",
        "an",
    }
    if not requested & cues[field] or requested - filler - cues[field] - set(
        words(topic)
    ):
        return None
    from .auto_recall import _phrase

    return field if _phrase(tokens, topic) else None


def message(row, agent):
    if agent == "codex":
        payload = row.get("payload") or {}
        if row.get("type") != "response_item" or payload.get("role") != "user":
            return None
        content = payload.get("content")
        kind = "input_text"
    else:
        if (
            row.get("type") != "user"
            or row.get("isMeta")
            or row.get("isSidechain")
            or row.get("toolUseResult")
        ):
            return None
        content = (row.get("message") or {}).get("content")
        kind = "text"
        if isinstance(content, str):
            return content
    if (
        isinstance(content, list)
        and len(content) == 1
        and isinstance(content[0], dict)
        and content[0].get("type") == kind
    ):
        return content[0].get("text")
    return None
