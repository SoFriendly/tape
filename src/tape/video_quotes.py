"""Locate literal phrases in player messages without sending dialogue to the model."""

import re
from dataclasses import asdict
from hashlib import blake2b
from unicodedata import normalize, unidata_version

from .recall import Answer
from .video_changes import GROUP
from .video_report import _fields

_WORDS = re.compile(r"\w+")
_BITS = 2048
_MAX_FILTERS = 192
_UNICODE = bytes(map(int, unidata_version.split(".")))
_QUESTION = re.compile(
    r"(?:(?P<label>.+?) (?:when i |the (?P<order>first|second|last) time i )|"
    r"when did i |(?P<count>how (?:often|many times) did i ))"
    r"(?:(?P<which>first|second|last) )?(?:mention(?:ed)?|say|said|write|wrote|type|typed) "
    r'(?:"(?P<straight>[^"]+)"|“(?P<curly>[^“”]+)”)\s*[.?!]?',
    re.IGNORECASE,
)
_FORBIDDEN = re.compile(
    r'\b(?:before|after|since|until|when|if|between|compare|versus|average|total|difference|changes?|now|current|or)\b|["“”]',
    re.IGNORECASE,
)


def _normalized(text):
    return " ".join(normalize("NFC", text.casefold()).split())


def _local_mask(words):
    value = 0
    for word in words:
        h = hash(word)
        value |= (1 << (h % 4096)) | (1 << ((h >> 16) % 4096))
    return value


def _word_bits(word):
    h = int.from_bytes(blake2b(word.encode(), digest_size=8).digest(), "little")
    bits = 0
    for shift in (0, 16, 32, 48):
        bits |= 1 << ((h >> shift) % _BITS)
    return bits


def _mask(words, lookup=_word_bits):
    value = 0
    for word in words:
        value |= lookup(word) if len(word) <= 64 else _word_bits(word)
    return value


def _stride(turns):
    """Double the represented interval whenever the directory reaches its bound."""
    stride = GROUP
    while turns > _MAX_FILTERS * stride:
        stride *= 2
    return stride


def extend_filters(filters, turn, events, lookup=_word_bits):
    stride = _stride(turn + 1)
    if stride != _stride(turn):
        filters = tuple(a | b for a, b in zip(filters[::2], filters[1::2], strict=True))
    terms = set()
    for event in events:
        text = event.get("player") if isinstance(event, dict) else None
        if isinstance(text, str):
            terms.update(_WORDS.findall(_normalized(text)))
    mask = _mask(terms, lookup)
    if turn % stride:
        return (*filters[:-1], filters[-1] | mask)
    return (*filters, mask)


def encode_filters(filters):
    return (
        b"QF1"
        + _UNICODE
        + b"".join(mask.to_bytes(_BITS // 8, "little") for mask in filters)
    )


def decode_filters(data, turns):
    if not data.startswith(b"QF1"):
        return None, data
    stride = _stride(turns)
    width = _BITS // 8
    end = 6 + width * ((turns + stride - 1) // stride)
    if len(data) <= end or data[end : end + 1] != b"[":
        raise ValueError("Truncated word filters")
    if data[3:6] != _UNICODE:
        # Normalization and word boundaries can change across Python releases.
        return None, data[end:]
    return tuple(
        int.from_bytes(data[i : i + width], "little") for i in range(6, end, width)
    ), data[end:]


class QuoteIndex:
    """Lazy, process-local word filters. A hit always requires checking the event."""

    def __init__(self):
        self.groups = {}

    def messages(self, game, words, reverse=False, *, any_word=False):
        """Visit messages in groups that could match at least one required mask."""
        size = len(game.rows)
        groups = range((size + GROUP - 1) // GROUP)
        directory = getattr(game, "event_directory", None)
        filters = getattr(directory, "word_filters", None)
        if filters is not None and directory.turns != size:
            filters = None
        mask_for = _mask if filters is not None else _local_mask
        masks = (
            tuple(mask_for([word]) for word in words)
            if any_word
            else (mask_for(words),)
        )
        stride = _stride(size)
        for group in reversed(groups) if reverse else groups:
            cached = (
                filters[group * GROUP // stride]
                if filters is not None
                else self.groups.get(group)
            )
            if cached is not None and not any(cached & mask == mask for mask in masks):
                continue
            start = group * GROUP
            end = min(size, start + GROUP)
            terms = set()
            for t in range(end - 1, start - 1, -1) if reverse else range(start, end):
                row = game.recall(t)
                events = row[1]
                for pos in (
                    reversed(range(len(events))) if reverse else range(len(events))
                ):
                    event = events[pos]
                    text = event.get("player") if isinstance(event, dict) else None
                    if not isinstance(text, str):
                        continue
                    message = _normalized(text)
                    if cached is None and end - start == GROUP:
                        terms.update(_WORDS.findall(message))
                    yield t, pos, row, message
            # Never cache a partially searched or still growing group.
            if cached is None and end - start == GROUP:
                self.groups[group] = _local_mask(terms)

    def find(self, game, phrase, which):
        needle = _normalized(phrase)
        if not needle:
            return "invalid", None
        pattern = re.compile(
            (r"(?<!\w)" if _WORDS.match(needle) else "")
            + re.escape(needle)
            + (r"(?!\w)" if _WORDS.match(needle[-1]) else "")
        )
        required = _WORDS.findall(needle)
        count = 0
        found = None
        for t, pos, row, message in self.messages(game, required, which == "last"):
            if not pattern.search(message):
                continue
            count += 1
            if which == "count":
                continue
            if which == "unique" and found is not None:
                return "ambiguous", None
            found = (t, pos, row)
            if which in ("first", "last") or (which == "second" and count == 2):
                return "ok", found
        if which == "count":
            return "ok", count
        if which == "unique" and found is not None:
            return "ok", found
        return "unknown", None


def ask_quote(reader, question, model):
    if not re.search(r'["“”]', question):
        return None

    def reply(answer, plan=None, tokens=0):
        return {"answer": asdict(answer), "plan": plan, "tokens": tokens}

    match = _QUESTION.fullmatch(question.strip())
    if not match:
        if re.search(
            r"\b(?:mention(?:ed)?|say|said|write|wrote|type|typed)\s+[\"“]",
            question,
            re.IGNORECASE,
        ):
            return reply(Answer("invalid"))
        return None
    label = match["label"]
    phrase = match["straight"] or match["curly"]
    if match["which"] and match["order"]:
        return reply(Answer("invalid"))
    which = (match["which"] or match["order"] or "unique").casefold()
    if (label and _FORBIDDEN.search(label)) or (match["count"] and match["which"]):
        return reply(Answer("invalid"))
    if match["count"]:
        which = "count"
    plan = {"player_phrase": phrase, "which": which}
    status, hit = reader.quote_index.find(reader.game, phrase, which)
    if status != "ok":
        return reply(Answer(status), plan)
    if which == "count":
        plan["count"] = {"since": 0, "through": len(reader.game.rows) - 1}
        return reply(Answer("ok", field="count", value=hit), plan)
    t, pos, row = hit
    if not label:
        return reply(Answer("ok", t, "turn", t, t, pos), plan)
    reader.refresh()
    paths, tokens = _fields(reader, label, model)
    if not paths or len(set(paths)) != len(paths):
        return reply(Answer("invalid"), plan, tokens)
    plan["fields"] = paths
    record = {"turn": t, "event": pos}
    for path in paths:
        if path == "state.inventory" and "inventory" in row[0]:
            record[path] = row[0]["inventory"]
            continue
        value = reader._resolve_row(row, t, path, t, pos)
        if value.status != "ok":
            return reply(Answer(value.status), plan, tokens)
        record[path] = value.value
    if len(paths) == 1:
        return reply(Answer("ok", t, paths[0], record[paths[0]], t, pos), plan, tokens)
    return reply(Answer("ok", t, "turns", [record], t, pos), plan, tokens)
