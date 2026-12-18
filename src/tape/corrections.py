"""Invalidate stale approvals locally without exporting a replacement or a reason."""

import itertools
import json
import re
from collections import defaultdict
from typing import NamedTuple

from .auto_recall import _SENSITIVE
from .peer import digest
from .review_quotes import _polarity
from .statements import (
    _FORMS,
    _HEDGE,
    _PRIVATE,
    _START,
    _TOPIC,
    extract,
)
from .statements import record as statement_record


def tracked(record):
    """Watch independently selected context too, unless the reply replaces it."""
    final = record["statements"][-1]
    yield final
    context = record.get("context")
    if context and not explicit_change(context, final):
        yield context


def watched_sources(scope, path, record):
    # Preserve existing final-statement hold keys across upgrades.
    return {digest([scope, path, s]): s for s in tracked(record)}


def latest_hold(paused, scope, path, record):
    return max(
        (paused[k] for k in watched_sources(scope, path, record) if k in paused),
        key=lambda reason: reason["time"],
        default=None,
    )


def holds(home):
    cursor = home / "cursor.json"
    return json.loads(cursor.read_bytes()).get("holds", {}) if cursor.is_file() else {}


def pending(home, scope, items, remote):
    from .catalog import projects

    if not items and not remote:
        return {}
    path = projects(home)[scope]
    paused = holds(home)
    result = {}
    for source in (remote, items):
        for topic, record in source.items():
            reason = latest_hold(paused, scope, path, record)
            if reason:
                if (
                    source is remote
                    and topic in items
                    and items[topic]["statements"][-1]["timestamp"] >= reason["time"]
                ):
                    # A newly reviewed local correction can supersede the stale peer copy here.
                    continue
                result[topic] = reason["key"]
    return result


def filter_records(home, scope, items, remote):
    for topic in pending(home, scope, items, remote):
        items.pop(topic, None)
        remote.pop(topic, None)
    for topic in pending(home, scope, {}, remote):
        remote.pop(topic, None)


class _Choice(NamedTuple):
    subject: str
    value: str | None
    prior: str | None = None
    review_only: bool = False


# Additional private review triggers. Do not expand automatic statement capture.
_CHANGE = rf"(?: from (?P<prior>{_TOPIC}))? to (?P<value>{_TOPIC})"
_EDITS = [
    (
        "preference",
        rf"I changed (?:my (?P<topic>{_TOPIC}) preference|my preference for (?P<target>{_TOPIC}?))"
        + _CHANGE,
    ),
    (
        "decision",
        rf"(?:we changed our|I changed my) decision for (?P<topic>{_TOPIC}?)" + _CHANGE,
    ),
    (
        "preference",
        rf"I (?:don['’]?t|do not) (?:want|prefer) (?P<prior>{_TOPIC}) for (?P<topic>{_TOPIC}) anymore",
    ),
    (
        "preference",
        rf"I no longer (?:want|prefer) (?P<prior>{_TOPIC}) for (?P<topic>{_TOPIC})",
    ),
    ("switch", r"(?P<actor>I|we) switched" + _CHANGE + rf" for (?P<topic>{_TOPIC})"),
]
_EDITS = [
    (kind, re.compile(_START + pattern + r"[.!]?", re.IGNORECASE))
    for kind, pattern in _EDITS
]
_AMBIGUOUS = re.compile(
    r"\b(?:from|to|for|and|or|but|not|instead|unless|until|because|except|when|never|only|still|no|it|that|this|them|those|sometimes|temporarily)\b",
    re.IGNORECASE,
)


def _edit(text):
    if (
        not isinstance(text, str)
        or len(text) > 450
        or not text.isprintable()
        or _SENSITIVE.search(text)
        or _PRIVATE.search(text)
        or _HEDGE.search(text)
    ):
        return None
    for kind, pattern in _EDITS:
        if not (match := pattern.fullmatch(text.strip())):
            continue
        fields = match.groupdict()
        topic = fields["topic"] or fields["target"]
        prior = fields.get("prior")
        value = fields.get("value")
        if any(_AMBIGUOUS.search(s) for s in (topic, prior, value) if s):
            return None
        switch = kind == "switch"
        if switch:
            kind = "preference" if fields["actor"].casefold() == "i" else "decision"
        if named := statement_record(kind, topic, None):
            return _Choice(
                named[0], value and value.casefold(), prior and prior.casefold(), switch
            )
    # Local decision-head fallback for natural-language withdrawals/reversals.
    from . import classifier

    if classifier.available():
        pred = classifier.predict("statement", text.strip())
        if pred and pred[0] == "retraction" and pred[1] >= 0.70:
            topic_match = re.search(
                r"\b(?:for|on|about) (?:the |our |my )?(" + _TOPIC + r")[.!]?$",
                text.strip(),
                re.IGNORECASE,
            )
            if topic_match and not _AMBIGUOUS.search(topic_match[1]):
                kind = (
                    "decision"
                    if re.search(r"\b(?:decision|choice)\b", text, re.IGNORECASE)
                    else "preference"
                )
                if named := statement_record(kind, topic_match[1], None):
                    return _Choice(named[0], None, None, False)
    return None


def _explicit(text):
    if edit := _edit(text):
        return edit
    result = extract(text)
    if result and result[0].startswith(
        ("statement.preference.", "statement.decision.")
    ):
        if not result[1]:
            return _Choice(result[0], None)
        for kind, pattern in _FORMS:
            match = re.fullmatch(
                _START + pattern, text.strip().rstrip(".!"), re.IGNORECASE
            )
            if match and kind in ("preference", "decision"):
                return _Choice(result[0], " ".join(match["value"].casefold().split()))
    return None


def explicit_change(before, after):
    """Two named choices in source order. Never treat a withdrawal as a new value."""
    if after["timestamp"] <= before["timestamp"]:
        return None
    left = _explicit(before["quote"])
    right = _explicit(after["quote"])
    if (
        left
        and right
        and not (left.review_only or right.review_only)
        and (not right.prior or right.prior == left.value)
        and left.subject == right.subject
        and left.value
        and right.value
        and left.value != right.value
    ):
        return left.subject.split(".")[1]
    return None


def explicit_history(rows):
    """Every transition must change the same named choice in time order."""
    return len(rows) > 1 and all(
        explicit_change(before, after) for before, after in itertools.pairwise(rows)
    )


def boundary(statements):
    """Indices address only the quotes that survived approval and correction checks."""
    if len(statements) < 2:
        return None
    first, second = statements[-2:]
    kind = explicit_change(first, second)
    if (
        not kind
        and (first["agent"], first["session"]) == (second["agent"], second["session"])
        and 0 < second["timestamp"] - first["timestamp"] <= 900
    ):
        a, b = _polarity(first["quote"]), _polarity(second["quote"])
        if a and b and a[0] == b[0] and a[1] != b[1]:
            kind = "opposite wording"
    if not kind:
        return None
    return {
        "before_index": len(statements) - 2,
        "after_index": len(statements) - 1,
        "kind": kind,
        "limits": "Only approved quotes in this record. Other changes may be missing. Cite both sources.",
    }


def _overturns(saved, entry, previous, segment):
    source = entry["source"]
    same = saved["session"] == source["session"] and saved["agent"] == source["agent"]
    if same and source["turn"] + 1 <= saved["line"]:
        return False
    delta = source["timestamp"] - saved["timestamp"]
    if delta < 0 or (not same and delta == 0):
        return False
    # An explicit replacement or withdrawal can come from another agent.
    original = _explicit(saved["quote"])
    if original and original.value:
        change = _explicit(entry["quote"])
        if change and change.subject == original.subject:
            return (
                not change.prior or change.prior == original.value
            ) and original.value != change.value
    # Short replies like "it's not ..." need a verified preceding source.
    if not same or not previous or previous[0] != segment or delta > 900:
        return False
    prev = previous[1]
    if (
        prev["source"]["turn"] + 1 != saved["line"]
        or prev["quote"] != saved["quote"]
        or prev["source"]["timestamp"] != saved["timestamp"]
    ):
        return False
    first = _polarity(saved["quote"])
    second = _polarity(entry["quote"])
    return bool(first and second and first[0] == second[0] and first[1] != second[1])


class Superseded(ValueError):
    """Local owner review can navigate to the newer source without sharing it."""

    def __init__(self, scope, entry):
        super().__init__("A later message changes this statement")
        self.key = digest([scope, entry["source"], entry["quote"]])
        self.session = entry["source"]["session"]


class ReviewCheck:
    """Apply the watcher's rules during the same project scan as approval."""

    def __init__(self):
        self.choices = defaultdict(list)
        self.reversals = {}

    def observe(self, turns, pairs):
        for _, entry in turns:
            if not entry:
                continue
            candidate = {"quote": entry["quote"], "source": entry["source"]}
            if choice := _explicit(entry["quote"]):
                self.choices[choice.subject].append(candidate)
            src = entry["source"]
            for other in pairs.get(src["turn"], []):
                if other["source"]["turn"] > src["turn"]:
                    self.reversals[digest(candidate)] = other

    def check_record(self, scope, record):
        for statement in tracked(record):
            self.check(scope, statement)

    def check(self, scope, saved):
        original = _explicit(saved["quote"])
        if original and original.value:
            changed = [
                entry
                for entry in self.choices[original.subject]
                if _overturns(saved, entry, None, None)
            ]
            if changed:
                raise Superseded(
                    scope,
                    max(
                        changed,
                        key=lambda e: (e["source"]["timestamp"], e["source"]["turn"]),
                    ),
                )
        source = {k: saved[k] for k in ("agent", "session", "timestamp")}
        source["turn"] = saved["line"] - 1
        if later := self.reversals.get(
            digest({"source": source, "quote": saved["quote"]})
        ):
            raise Superseded(scope, later)


class Watch:
    def __init__(self, home, projects, previous):
        from . import approved, paired_topics
        from .machines import peer

        self.active = defaultdict(dict)
        self.paused = dict(previous.get("holds", {}))
        self.previous = None
        received = peer(home, include_shared=True).get("shared", {})
        local = (home / "approved").is_dir()
        for scope, path in projects.items():
            sources = []
            if local:
                sources.append(
                    approved._read(
                        home / "approved" / (digest([scope, path]) + ".cart")
                    )
                )
            if scope in received:
                sources.append(paired_topics.received(home, scope)[0])
            for source in sources:
                for record in source.values():
                    self.active[scope].update(watched_sources(scope, path, record))

    def scopes_changed(self, previous):
        self.tokens = {
            s: digest(["named-edits-v1", sorted(rows)])
            for s, rows in self.active.items()
        }
        return {
            s
            for s, key in self.tokens.items()
            if previous.get("watch", {}).get(s) != key
        }

    def observe(self, scope, segment, entry):
        if entry and scope in self.active:
            for token, saved in self.active[scope].items():
                if _overturns(saved, entry, self.previous, segment):
                    stamp = entry["source"]["timestamp"]
                    if token not in self.paused or self.paused[token]["time"] < stamp:
                        self.paused[token] = {
                            "key": digest([scope, entry["source"], entry["quote"]]),
                            "time": stamp,
                        }
        self.previous = (segment, entry) if entry else None
