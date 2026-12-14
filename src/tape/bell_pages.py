"""Durable Bell Below turns with an atomic transition to sealed event pages."""

import json
import re
from array import array
from bisect import bisect_left, bisect_right
from copy import deepcopy
from dataclasses import asdict
from hashlib import blake2b, sha256
from struct import Struct

from .campaign import checked_row, dump
from .dm import qwen
from .event_feed import entry
from .event_pages import EventPages
from .live import CAPACITY
from .recall import _TURN_FIELDS, Reader, _rank, fields
from .video_quotes import _UNICODE, _WORDS, QuoteIndex, _normalized, ask_quote

_POSTING = Struct("<HB")
_VERSION = b"BQ1" + _UNICODE


def _fingerprint(word):
    return int.from_bytes(blake2b(word.encode(), digest_size=2).digest(), "little")


def _postings(items):
    data = bytearray(_VERSION)
    for slot, item in enumerate(items):
        for event in item["value"]["outcome"]:
            text = event.get("player")
            if isinstance(text, str):
                for code in sorted(
                    {_fingerprint(w) for w in _WORDS.findall(_normalized(text))}
                ):
                    data.extend(_POSTING.pack(code, slot))
    return bytes(data)


class BellQuotes(QuoteIndex):
    """Postings only select candidates. QuoteIndex.find checks the literal text."""

    def messages(self, game, words, reverse=False, *, any_word=False):
        if not words or not game.postings:
            yield from super().messages(game, words, reverse, any_word=any_word)
            return
        lists = [game.postings.get(_fingerprint(w), ()) for w in set(words)]
        lists.sort(key=len)
        candidates = set(lists[0])
        for other in lists[1:]:
            if any_word:
                candidates.update(other)
            elif candidates and len(other) <= 8 * len(candidates):
                # Common words cost more to scan than verifying the rare hits.
                candidates.intersection_update(other)
        # Legacy pages and the live tail must always be searched.
        for start, end in game.unindexed:
            candidates.update(range(start, end))
        candidates.update(range(game.archive.last, len(game)))
        for turn in sorted(candidates, reverse=reverse):
            row = game.recall(turn)
            for pos, event in enumerate(row[1]):
                text = event.get("player")
                if isinstance(text, str):
                    yield turn, pos, row, _normalized(text)


class BellPages:
    verbatim = True

    def __init__(self, path, *, codec, word_index=False, read_only=False):
        self.archive = EventPages(path, codec=codec, cache_pages=4, read_only=read_only)
        self.rows = self
        self.db = self.archive.db
        self.pending = []
        self.word_index = word_index
        self.postings = {}
        self.unindexed = []
        try:
            with self.db:
                self.db.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
                self.starts = [
                    s
                    for (s,) in self.db.execute(
                        "SELECT start FROM event_pages ORDER BY start"
                    )
                ]
                if self.starts:
                    last = self.starts[-1]
                    meta, digest = self.db.execute(
                        "SELECT directory,digest FROM event_pages WHERE start=?",
                        (last,),
                    ).fetchone()
                    if (
                        last + len(self.archive._directory(last, meta, digest)[-1]) - 1
                        != self.archive.last
                    ):
                        raise RuntimeError("Campaign changed while opening")
                if (
                    self.starts
                    and not self.db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bell_pending'"
                    ).fetchone()
                ):
                    raise ValueError("Expected a Bell Below archive")
                if not read_only:
                    self.db.execute(
                        "CREATE TABLE IF NOT EXISTS bell_pending(turn INTEGER PRIMARY KEY, raw BLOB NOT NULL, digest BLOB NOT NULL)"
                    )
                    self.db.execute(
                        "CREATE TABLE IF NOT EXISTS bell_words(start INTEGER PRIMARY KEY,data BLOB NOT NULL,digest BLOB NOT NULL)"
                    )
                has_words = self.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='bell_words'"
                ).fetchone()
                saved = (
                    {
                        start: (data, digest)
                        for start, data, digest in self.db.execute(
                            "SELECT start,data,digest FROM bell_words"
                        )
                    }
                    if has_words
                    else {}
                )
                for start, end in zip(
                    self.starts, self.starts[1:] + [self.archive.last + 1]
                ):
                    data, digest = saved.get(start, (b"", None))
                    if (
                        digest is not None
                        and sha256(start.to_bytes(8, "little") + data).digest()
                        != digest
                    ):
                        raise ValueError("Damaged dialogue index")
                    self._index_words(start, end, data)
                for turn, raw, digest in self.db.execute(
                    "SELECT * FROM bell_pending ORDER BY turn"
                ):
                    if turn != len(self) or sha256(raw).digest() != digest:
                        raise ValueError("Damaged pending turn")
                    event = json.loads(raw)
                    if event["time_ms"] != turn:
                        raise ValueError("Wrong pending turn")
                    self.pending.append(event)
                self._check_head()
        except Exception:
            self.archive.close()
            raise

    def __len__(self):
        return self.archive.last + len(self.pending)

    def _value(self, turn):
        if not 0 <= turn < len(self):
            raise IndexError(turn)
        if turn >= self.archive.last:
            value = deepcopy(self.pending[turn - self.archive.last]["value"])
        else:
            start = self.starts[bisect_right(self.starts, turn + 1) - 1]
            value = json.loads(self.archive.page(start)[2][turn + 1 - start])
        return value

    def recall(self, turn):
        value = self._value(turn)
        return [value["state"], value["outcome"]]

    __getitem__ = recall

    def _check_head(self):
        # Run under the write lock. A competing session may have sealed our tail.
        head = self.db.execute("SELECT max(start) FROM event_pages").fetchone()[0]
        count = self.db.execute("SELECT count(*) FROM bell_pending").fetchone()[0]
        if head != (self.starts[-1] if self.starts else None) or count != len(
            self.pending
        ):
            raise RuntimeError("Campaign changed in another session. Reopen it.")

    def record(self, state, events):
        if self.archive.read_only:
            raise PermissionError("Read-only campaign")
        checked_row(state, events)
        turn = len(self)
        if len(events) != int(turn > 0):
            raise ValueError("Expected one event per action")
        before = self.recall(turn - 1)[0] if turn else state
        event = events[0] if events else {}
        if turn and (
            not isinstance(event.get("action"), str)
            or type(event.get("succeeded")) is not bool
        ):
            raise ValueError("Expected a command and boolean outcome")
        verb, _, arg = event.get("action", "start").partition(" ")
        action = {"type": verb}
        if arg:
            action["dest" if verb == "go" else "item"] = arg
        item = entry(
            "bell", turn, before, state, action, events, success=event.get("succeeded")
        )
        if len(dump(item["value"]).encode()) > CAPACITY:
            raise ValueError("Turn exceeds event page capacity")
        if len(self.pending) == 63:
            self._seal(self.pending + [item])
            return
        raw = dump(item).encode()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._check_head()
            self.db.execute(
                "INSERT INTO bell_pending VALUES(?,?,?)",
                (turn, raw, sha256(raw).digest()),
            )
        self.pending.append(item)

    def _index_words(self, start, end, data):
        if not data.startswith(_VERSION):
            self.unindexed.append((start - 1, end - 1))
            return
        for code, slot in _POSTING.iter_unpack(data[len(_VERSION) :]):
            if start + slot >= end:
                raise ValueError("Invalid dialogue index position")
            self.postings.setdefault(code, array("Q")).append(start + slot - 1)

    def _seal(self, items):
        start = self.archive.last + 1
        data = _postings(items) if self.word_index else b""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._check_head()
            self.db.execute("DELETE FROM bell_pending")
            if data:
                digest = sha256(start.to_bytes(8, "little") + data).digest()
                self.db.execute(
                    "INSERT INTO bell_words VALUES(?,?,?)", (start, data, digest)
                )
            # EventPages.append commits its INSERT and this DELETE together.
            self.archive.append(items, author="world")
        self._index_words(start, start + len(items), data)
        self.starts.append(start)
        self.pending.clear()

    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        try:
            if kind is None and self.pending and not self.archive.read_only:
                self._seal(self.pending)
        finally:
            self.archive.close()


class BellReader(Reader):
    """Resolve structured plans from page directories and at most 63 pending events."""

    _words_through = 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.quote_index = BellQuotes()

    def _command(self, text):
        text = re.sub(r"\b(?:the|my|a|an) ", "", text.casefold())
        text = re.sub(r"^(took|picked up|pick up) ", "take ", text)
        text = re.sub(r"^dropped ", "drop ", text)
        text = re.sub(
            r"^(bought |(.+) purchase$)", lambda m: "buy " + (m[2] or ""), text
        )
        aliases = {
            "rang bell": "ring",
            "ring bell": "ring",
            "unlocked vault": "unlock",
            "unlock vault": "unlock",
        }
        command = aliases.get(text, text)
        return command if command in self.actions else None

    def _count_command(self, text, prompt):
        match = re.fullmatch(
            r"how (?:often|many times) did i (?:(?:try to|fail to|successfully|unsuccessfully) )?(.+)",
            text,
        )
        if match and (command := self._command(match[1])):
            return command, 0
        return super()._count_command(text, prompt)

    def _relative_plan(self, selector):
        match = re.fullmatch(
            r"i (?:(failed to|successfully|unsuccessfully) )?(.+)", selector.casefold()
        )
        if match and (command := self._command(match[2])):
            plan = {
                "concept": command,
                "occurrence": None,
                "unique": True,
                "plan_tokens": 0,
            }
            if match[1]:
                plan["succeeded"] = match[1] == "successfully"
            return plan
        return super()._relative_plan(selector)

    def _literal(self, question):
        text = question.casefold().strip(" ?!.")
        if re.fullmatch(r"what (?:oath|promise) did i (?:make|swear)", text):
            return {
                "terms": ["promise"],
                "field": "state.oath",
                "which": "unique",
                "offset": 0,
                "succeeded": True,
            }
        match = re.fullmatch(
            r"(.+?) (?:(?:immediately|just|right) )?(?:(when|after|before) |(?=the \w+ time i ))"
            r"(?:i (?:(first|second|third|last|[0-9]+(?:st|nd|rd|th)) )?|(?:my|the) (\w+) (?:time i )?)"
            r"(?:(failed to|successful|successfully|unsuccessfully) )?(.+)",
            text,
        )
        if not match:
            return None
        label, side, rank, ordinal, status, description = match.groups()
        if not side and not ordinal:
            return None
        if rank and _rank(rank) is None and rank != "last":
            description = rank + " " + description
            rank = None
        order = rank or ordinal
        which = ("last" if order == "last" else _rank(order)) if order else "unique"
        command = self._command(description)
        field = next(
            (
                k
                for k, v in _TURN_FIELDS.items()
                if re.fullmatch(v, label, re.IGNORECASE)
            ),
            None,
        )
        if label == "what happened":
            field = "event.outcome"
        field = field or self._inventory_target(label, exact=True)
        if (
            not field
            or not command
            or not which
            or (side == "before" and field.startswith("event."))
        ):
            return None
        plan = {
            "field": field,
            "which": which,
            "terms": [command],
            "offset": -1 if side == "before" else 0,
        }
        if status:
            plan["succeeded"] = status.startswith("success")
        return plan

    def ask(self, question):
        report = ask_quote(self, question, qwen)
        if report is not None:
            return report
        plan = self._literal(question)
        if plan:
            return {"answer": asdict(self.lookup(plan)), "plan": plan, "tokens": 0}
        return super().ask(question)

    def refresh(self):
        if not self.paths:
            from .play import START

            self.paths.update(k for k, _ in fields(START, "state"))
            self._inventory_schema()
            self.paths.update(
                "event." + k
                for k in (
                    "action",
                    "player",
                    "succeeded",
                    "outcome",
                    "source_turn",
                    "source_event",
                )
            )
        self.indexed = len(self.game)

    def _positions(self, command, succeeded):
        verb, _, arg = command.partition(" ")
        tag = None
        if arg:
            tag = "arg:" + ("dest:" if verb == "go" else "item:") + arg
        archived = self.game.archive.index.get(
            ("world", "bell:" + verb, succeeded, tag), ()
        )
        recent = [
            e["time_ms"]
            for e in self.game.pending
            if e["time_ms"]
            and (succeeded is None or e["value"]["success"] is succeeded)
            and e["value"]["outcome"][0]["action"] == command
        ]
        return archived, recent

    def ordinal_match(self, action, number, succeeded):
        archived, recent = self._positions(action, succeeded)
        if not 1 <= number <= len(archived) + len(recent):
            return None
        if number <= len(archived):
            return archived[number - 1][0], 0
        return recent[number - 1 - len(archived)], 0

    def outcome_matches(self, action, which, succeeded):
        archived, recent = self._positions(action, succeeded)
        # The caller needs only one endpoint, or two hits to disambiguate.
        if which == "last":
            if recent:
                return [(recent[-1], 0)]
            return [(archived[-1][0], 0)] if archived else []
        return (
            [(row[0], 0) for row in archived[:2]] + [(turn, 0) for turn in recent[:2]]
        )[:2]

    def matches(self, terms, which):
        command = " ".join(terms).casefold()
        if command in self.actions:
            return self.outcome_matches(command, which, None)
        for turn in range(self._words_through, len(self.game)):
            for pos, event in enumerate(self.game.recall(turn)[1]):
                self._index_words(turn, pos, event)
        self._words_through = len(self.game)
        return super().matches(terms, which)

    def _count_range(self, action, since, through, succeeded):
        archived, recent = self._positions(action, succeeded)
        return (
            bisect_left(archived, (through + 1,))
            - bisect_left(archived, (since,))
            + bisect_right(recent, through)
            - bisect_left(recent, since)
        )

    def _count_filtered(
        self, action, since, through, succeeded, item, held, place, vault
    ):
        archived, recent = self._positions(action, succeeded)
        lo = bisect_left(archived, (since,))
        hi = bisect_left(archived, (through + 1,))
        total = 0
        for i in range(lo, hi + len(recent)):
            turn = archived[i][0] if i < hi else recent[i - hi]
            if not since <= turn <= through:
                continue
            event = self.game._value(turn)
            before = event["state"] | event["undo"]
            if vault is not None and before["vault_open"] is not vault:
                continue
            if place is not None and before["player"]["location"] != place:
                continue
            if item is not None and (before["inventory"].get(item, 0) > 0) != held:
                continue
            total += 1
        return total
