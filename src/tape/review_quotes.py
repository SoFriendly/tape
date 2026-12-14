"""Private Deck review cues. No inference, persistence or automatic injection."""

import re

from .auto_recall import _SENSITIVE
from .statements import _PRIVATE, extract

_CUES = {
    "correction": r"\b(?:correction|i was wrong|i meant|i mean|actually|turns out|no longer|my mistake|i take that back)\b",
    "failure": r"\b(?:failed|broken|crash(?:ed|es)?|regression|broke|doesn['’]?t work|didn['’]?t work|not working|no improvement|reverted)\b",
    "experiment": r"\b(?:i|we) (?:just |already )?(?:tried|tested|ran|flashed|built|experimented)\b",
    "decision": r"\b(?:(?:i|we) (?:chose|decided|selected)|let['’]?s (?:use|keep|go with|switch to))\b",
    "preference": r"\b(?:i (?:would |still |now )?(?:prefer|want|like)|i['’]d prefer|my preference)\b",
}
_RULES = [
    (label, re.compile(pattern, re.IGNORECASE)) for label, pattern in _CUES.items()
]


def candidate(text):
    if (
        not isinstance(text, str)
        or not text.isprintable()
        or len(text) > 450
        or "?" in text
        or _SENSITIVE.search(text)
        or _PRIVATE.search(text)
    ):
        return None
    explicit = extract(text)
    if explicit:
        label = explicit[0].split(".")[1]
        if not explicit[1]:
            label = "correction"
    else:
        label = next((label for label, rule in _RULES if rule.search(text)), None)
    if label:
        return "review." + label, {"user quote": text}
    return None


def _polarity(quote):
    """Recognize simple statements with one optional 'not'. Preserve subject and numbers."""
    if (
        "?" in quote
        or len(quote) > 450
        or re.search(r"[.!;\n](?=.)", quote.strip().rstrip(".!"))
    ):
        return None
    text = quote.casefold().replace("’", "'").strip().rstrip(".!")
    if re.search(
        r"\b(if|maybe|might|probably|possibly|assume|think|unless|never|no|except|but|or|and|should|could|would)\b",
        text,
    ):
        return None
    text = re.sub(
        r"^(?:(?:ok|okay|confirmed|actually|correction|update)[, :]+)+", "", text
    )
    text = re.sub(r"^it'?s ", "it is ", text)
    text = re.sub(r"\b(is|was|are|were|does|did|do)n't\b", r"\1 not", text)
    text = re.sub(r" as well$", "", text)
    m = re.fullmatch(
        r"([\w -]+? (?:is|was|are|were|does|did|do)) (not )?([\w .-]+)", text
    )
    if not m or re.search(r"\bnot\b", m[1] + " " + m[3]) or len(m[3].split()) < 2:
        return None
    return (m[1], m[3]), bool(m[2])


def paired_statements(entries):
    """Compare consecutive visible user turns, across no hidden user or scope boundary."""
    pairs = {}
    prev = None
    for segment, entry in entries:
        reading = _polarity(entry["quote"]) if entry else None
        if reading and prev:
            old_segment, old, prior = prev
            gap = entry["source"]["timestamp"] - old["source"]["timestamp"]
            if (
                old_segment == segment
                and 0 <= gap <= 900
                and reading[0] == prior[0]
                and reading[1] != prior[1]
            ):
                for left, right in ((old, entry), (entry, old)):
                    pairs.setdefault(left["source"]["turn"], []).append(
                        {"source": right["source"], "quote": right["quote"]}
                    )
        prev = (segment, entry, reading) if reading else None
    return pairs
