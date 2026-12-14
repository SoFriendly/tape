"""Optional event directory carried in the last compact video picture."""

import itertools
import json
import re
import struct
from base64 import b64decode, b64encode
from dataclasses import asdict
from functools import cached_property, lru_cache, partial

from . import video_changes, video_signatures
from .campaign import dump
from .dm import qwen
from .recall import (
    _RANKS,
    _TURN_FIELDS,
    Answer,
    Reader,
    _plan_action,
    _rank,
    fields,
    words,
)
from .video_find import ask_find, find_event
from .video_quotes import (
    QuoteIndex,
    _word_bits,
    ask_quote,
    decode_filters,
    encode_filters,
    extend_filters,
)
from .video_report import ask_turns
from .video_signatures import STANDARD

_ORDER = r"(" + "|".join(_RANKS) + r"|last|[0-9][0-9,]*(?:st|nd|rd|th))"
GROUP = video_changes.GROUP
# One count per group, bounded by the capacity of a single compact picture.
_MAX_GROUPS = 8064


def _counts_bytes(counts):
    if max(counts) > 15:
        return b"\x08" + counts
    # The lower nibble holds the earlier group. No carries across bytes.
    low = int.from_bytes(counts[::2], "little")
    high = int.from_bytes(counts[1::2], "little")
    return b"\x04" + (low | (high << 4)).to_bytes((len(counts) + 1) // 2, "little")


def _unpack_counts(data, groups):
    if not data or data[0] not in (4, 8):
        raise ValueError("Invalid video rank width")
    size = (groups * data[0] + 7) // 8
    values = data[1 : 1 + size]
    if len(values) != size:
        raise ValueError("Truncated video ranks")
    if data[0] == 4:
        values = bytes(n for pair in values for n in (pair & 15, pair >> 4))
        if any(values[groups:]):
            raise ValueError("Invalid video rank padding")
    return values[:groups], data[1 + size :]


class EventDirectory:
    """Track counts and first, second and last positions for each action and outcome."""

    def __init__(self, *, word_index=False):
        self.word_filters = () if word_index else None
        self._word_cache = None
        self.paths = set()
        self.stats = {}
        self.blocks = {}
        self.turns = 0
        self.extra_groups = 0
        self.extra_turns = ()
        self.signatures = {}
        self._signature_cache = None
        self.previous = None
        self.masks = [0] * len(video_changes.SPAN_KEYS)
        self.transitions = [(0, 0)] * len(video_changes.FILTERS)

    def resume(self, game):
        if self.transitions is not None and self.previous is None and self.turns:
            self.previous = video_changes.project(game.recall(self.turns - 1)[0])

    def extended(self, turn, state, events):
        index = EventDirectory()
        index.word_filters = self.word_filters
        index._word_cache = self._word_cache
        index.previous = self.previous
        index.masks = self.masks.copy()
        index.transitions = (
            self.transitions.copy() if self.transitions is not None else None
        )
        index.paths = self.paths.copy()
        index.stats = self.stats.copy()
        index.blocks = self.blocks.copy()
        index.turns = self.turns
        index.extra_groups = self.extra_groups
        index.extra_turns = self.extra_turns
        index._signature_cache = self._signature_cache
        index.signatures = (
            self.signatures.copy() if self.signatures is not None else None
        )
        index.add(turn, state, events)
        return index

    def add(self, turn, state, events):
        if self.word_filters is not None:
            if turn != self.turns:
                raise ValueError("Word index requires consecutive turns")
            if self._word_cache is None:
                # Shared only by successive snapshots of this writer. Cache
                # contents are independent of which appends were committed.
                self._word_cache = lru_cache(256)(_word_bits)
            self.word_filters = extend_filters(
                self.word_filters, turn, events, self._word_cache
            )
        values = dict(fields(state, "state"))
        self.paths.update(values)
        video_changes.update(self, turn, state, values)
        if turn != self.turns or turn // GROUP >= _MAX_GROUPS:
            self.extra_groups = None
            self.extra_turns = None
            self.signatures = None
        self.turns = turn + 1
        for pos, event in enumerate(events):
            if not isinstance(event, dict) or not event:
                self.paths.add("event")
                continue
            signature = None
            if self.extra_groups is not None and not STANDARD.issuperset(event):
                if self.signatures is not None:
                    if self._signature_cache is None:
                        # Keep bool, int and float distinct, just like the matcher.
                        self._signature_cache = lru_cache(128, typed=True)(
                            video_signatures._code
                        )
                    signature = set()
                self.extra_groups |= 1 << (turn // GROUP)
                if self.extra_turns is not None and self.extra_turns[-1:] != (turn,):
                    self.extra_turns = (
                        (*self.extra_turns, turn)
                        if len(self.extra_turns) < 64
                        else None
                    )
            video_signatures.collect(
                event, self.paths, signature, self._signature_cache
            )
            if signature is not None:
                self.signatures = video_signatures.add(self.signatures, turn, signature)
            if not isinstance(event.get("action"), str):
                continue
            action = event["action"]
            status = event.get("succeeded")
            label = "+" if status is True else "-" if status is False else "?"
            # Only outcome columns are stored. Sum them for unfiltered attempts.
            key = label + action
            group = turn // GROUP
            if group < _MAX_GROUPS and self.stats.get(key, [0])[0] == 3:
                self.blocks[key] = self._rare_counts(key, group + 1)
            if group < _MAX_GROUPS and key in self.blocks:
                counts = self.blocks.get(key, b"").ljust(group + 1, b"\0")
                if counts[-1] < 255:
                    self.blocks[key] = counts[:-1] + bytes([counts[-1] + 1])
                else:
                    del self.blocks[key]
            for prefix in ("*", label):
                key = prefix + action
                record = self.stats[key] = self.stats.get(key, [0]).copy()
                record[0] += 1
                if len(record) < 4:
                    record.append((turn, pos))
                else:
                    record[-1] = (turn, pos)

    def encode(self, limit=4032):
        prefix = b""
        if self.extra_groups:
            groups = (self.turns + GROUP - 1) // GROUP
            width = (groups + 7) // 8
            if (
                self.extra_turns
                and self.turns <= 65536
                and 1 + 2 * len(self.extra_turns) <= width
            ):
                prefix = b"EX2" + struct.pack(
                    f"<B{len(self.extra_turns)}H",
                    len(self.extra_turns),
                    *self.extra_turns,
                )
            else:
                prefix = b"EX1" + self.extra_groups.to_bytes(width, "little")
        signature_data = b""
        if self.signatures and self.extra_turns is None and prefix:
            signature_data = video_signatures.encode(self.signatures)
        # Optional change masks consume remaining space. Reserve a small
        # filter first, but never displace the mandatory event summary.
        reserve = len(signature_data) if len(signature_data) <= 128 else 0
        data = self._encode_events(limit - len(prefix) - reserve)
        if len(prefix) + len(data) > limit:
            prefix = b""
        if self.word_filters is not None:
            filters = encode_filters(self.word_filters)
            if len(prefix) + len(filters) + len(data) <= limit:
                data = filters + data
        if prefix and len(prefix) + len(signature_data) + len(data) <= limit:
            prefix += signature_data
        return prefix + data

    def _encode_events(self, limit):
        summary = dump([sorted(self.paths), self.stats]).encode()
        groups = (self.turns + GROUP - 1) // GROUP
        if groups > _MAX_GROUPS or len(summary) >= limit:
            return summary
        extra = bytearray(b"\0")
        for key, entry in self.stats.items():
            if key.startswith("*") or entry[0] <= 3:
                continue
            if key not in self.blocks:
                return summary
            extra.extend(_counts_bytes(self.blocks[key].ljust(groups, b"\0")))
            if len(summary) + len(extra) > limit:
                return summary
        if self.transitions is not None:
            extended = summary[:-1] + b"," + dump(self.transitions).encode() + b"]"
            if len(extended) + (len(extra) if len(extra) > 1 else 0) <= limit:
                summary = extended
                space = limit - len(summary) - (len(extra) if len(extra) > 1 else 0)
                encoded = []
                for mask in self.masks:
                    word = b64encode(
                        mask.to_bytes((mask.bit_length() + 7) // 8, "little")
                    ).decode("ascii")
                    if len(word) + 3 + 2 > space:
                        break
                    encoded.append(word)
                    space -= len(word) + 3
                if encoded:
                    summary = summary[:-1] + b"," + dump(encoded).encode() + b"]"
        return summary + extra if len(extra) > 1 else summary

    @classmethod
    def decode(cls, data, turns):
        extra_groups = None
        extra_turns = None
        if data.startswith(b"EX2"):
            if (
                len(data) < 4
                or not 1 <= data[3] <= 64
                or turns > 65536
                or len(data) <= 4 + 2 * data[3]
            ):
                raise ValueError("Invalid extra event turns")
            extra_turns = struct.unpack_from(f"<{data[3]}H", data, 4)
            if extra_turns[-1] >= turns or any(
                a >= b for a, b in itertools.pairwise(extra_turns)
            ):
                raise ValueError("Invalid extra event turns")
            extra_groups = 0
            for t in extra_turns:
                extra_groups |= 1 << (t // GROUP)
            data = data[4 + 2 * len(extra_turns) :]
        elif data.startswith(b"EX1"):
            groups = (turns + GROUP - 1) // GROUP
            end = 3 + (groups + 7) // 8
            extra_groups = int.from_bytes(data[3:end], "little")
            if (
                not extra_groups
                or groups > _MAX_GROUPS
                or extra_groups.bit_length() > groups
            ):
                raise ValueError("Invalid extra event groups")
            data = data[end:]
        signatures, data = video_signatures.decode(data, turns)
        if signatures is not None and (
            not extra_groups or turns > 65536 or extra_turns is not None
        ):
            raise ValueError("Unexpected event signature table")
        filters, data = decode_filters(data, turns)
        summary, separator, ranks = data.partition(b"\0")
        parts = json.loads(summary)
        if len(parts) not in (2, 3, 4):
            raise ValueError("Invalid directory")
        paths, stats = parts[:2]
        groups = (turns + GROUP - 1) // GROUP
        if separator and (not ranks or groups > _MAX_GROUPS):
            raise ValueError("Invalid video rank index")
        index = cls()
        index.word_filters = filters
        index.transitions = (
            video_changes.decode(parts[2], turns) if len(parts) >= 3 else None
        )
        index.masks = []
        if len(parts) == 4:
            if not isinstance(parts[3], list) or len(parts[3]) > len(
                video_changes.SPAN_KEYS
            ):
                raise ValueError("Invalid group masks")
            for word in parts[3]:
                if not isinstance(word, str) or not word.isascii():
                    raise ValueError("Invalid group mask")
                mask = int.from_bytes(b64decode(word, validate=True), "little")
                if mask.bit_length() > groups:
                    raise ValueError("Invalid group mask")
                index.masks.append(mask)
        index.paths.update(paths)
        # A legacy directory with custom fields has no evidence of where
        # they occurred. Keep scanning it even after subsequent appends.
        if (
            extra_groups is not None
            or groups > _MAX_GROUPS
            or any(
                p.startswith("event.") and p.split(".")[1] not in STANDARD
                for p in paths
            )
        ):
            index.extra_groups = extra_groups
            index.extra_turns = extra_turns
            index.signatures = signatures
        index.turns = turns
        for key, (count, *positions) in stats.items():
            if (
                not key
                or key[0] not in "*+-?"
                or type(count) is not int
                or count < 1
                or len(positions) != min(count, 3)
                or any(
                    type(t) is not int
                    or not 0 <= t < turns
                    or type(i) is not int
                    or i < 0
                    for t, i in positions
                )
                or any(a >= b for a, b in itertools.pairwise(positions))
            ):
                raise ValueError("Invalid video event directory")
            index.stats[key] = [count, *map(tuple, positions)]
            if key.startswith("*") or groups > _MAX_GROUPS:
                continue
            if count > 3 and separator:
                counts, ranks = _unpack_counts(ranks, groups)
                if sum(counts) != count:
                    raise ValueError("Video ranks disagree with action count")
                index.blocks[key] = counts
        if ranks:
            raise ValueError("Unexpected video rank data")
        return index

    def _rare_counts(self, key, groups):
        counts = bytearray(groups)
        for turn, _ in self.stats[key][1:]:
            counts[turn // GROUP] += 1
        return bytes(counts)

    def counts(self, action, succeeded):
        """Return exact counts by group, or None for a summary-only archive."""
        groups = (self.turns + GROUP - 1) // GROUP
        if groups > _MAX_GROUPS:
            return None
        columns = []
        for prefix in "+-?" if succeeded is None else "+" if succeeded else "-":
            key = prefix + action
            if key not in self.stats:
                continue
            if self.stats[key][0] <= 3:
                columns.append(self._rare_counts(key, groups))
                continue
            if key not in self.blocks:
                return None
            columns.append(self.blocks[key].ljust(groups, b"\0"))
        if len(columns) == 1:
            return columns[0]
        return (
            [sum(row) for row in zip(*columns, strict=True)]
            if columns
            else bytes(groups)
        )

    def entry(self, action, succeeded):
        if succeeded is not None and "?" + action in self.stats:
            return None
        prefix = "*" if succeeded is None else "+" if succeeded else "-"
        return self.stats.get(prefix + action, [0])


class VideoReader(Reader):
    """Use the directory when available. Preserve scan semantics for other queries."""

    @property
    def directory(self):
        return self.game.event_directory

    def refresh(self):
        if self.directory is None:
            return super().refresh()
        self._inventory_schema()
        self.paths.update(self.directory.paths)
        self.indexed = len(self.game.rows)

    def matches(self, terms, which):
        if self.directory is None:
            return super().matches(terms, which)
        action = " ".join(terms).casefold()
        if action in self.actions:
            return self.outcome_matches(action, which, None)
        required = words(" ".join(terms))
        return [
            (turn, pos)
            for turn, (_, events) in enumerate(self.game.rows)
            for pos, event in enumerate(events)
            if required <= words(dump(event))
        ]

    def outcome_matches(self, action, which, succeeded):
        if self.directory is None:
            return super().outcome_matches(action, which, succeeded)
        entry = self.directory.entry(action, succeeded)
        if not entry or not entry[0]:
            return []
        return entry[-1:] if which == "last" else entry[1:3]

    def _positions(self, action, succeeded, start, end):
        for turn in range(start, end):
            for pos, event in enumerate(self.game.recall(turn)[1]):
                if (
                    isinstance(event, dict)
                    and event.get("action") == action
                    and (succeeded is None or event.get("succeeded") is succeeded)
                ):
                    yield turn, pos

    def ordinal_match(self, action, number, succeeded):
        if type(number) is not int or number < 1:
            return None
        if self.directory is not None:
            entry = self.directory.entry(action, succeeded)
            if not entry or number > entry[0]:
                return None
            if number == entry[0]:
                return entry[-1]
            if number in (1, 2):
                return entry[number]
            counts = self.directory.counts(action, succeeded)
            if counts is not None:
                for group, total in enumerate(counts):
                    if number > total:
                        number -= total
                        continue
                    start = group * GROUP
                    end = min(start + GROUP, len(self.game.rows))
                    for position in self._positions(action, succeeded, start, end):
                        number -= 1
                        if not number:
                            return position
                    break
                raise ValueError("Event positions disagree with video ranks")
        return super().ordinal_match(action, number, succeeded)

    def _count_range(self, action, since, through, succeeded):
        if self.directory is not None:
            entry = self.directory.entry(action, succeeded)
            if not entry:
                return None
            size = len(self.game.rows)
            if not entry[0] or (since == 0 and through == size - 1):
                return entry[0]
            counts = self.directory.counts(action, succeeded)
            if counts is not None:
                total = 0
                for group in range(since // GROUP, through // GROUP + 1):
                    start = group * GROUP
                    end = min(start + GROUP, size)
                    if since <= start and end <= through + 1:
                        total += counts[group]
                    elif counts[group]:
                        total += sum(
                            1
                            for _ in self._positions(
                                action,
                                succeeded,
                                max(start, since),
                                min(end, through + 1),
                            )
                        )
                return total
        return super()._count_range(action, since, through, succeeded)

    def transition(self, action, which, succeeded=True):
        """Return the matched turn's events and changed top-level state fields."""
        if (
            action not in self.actions
            or (
                which not in ("first", "second", "last")
                and not (type(which) is int and which > 0)
            )
            or (succeeded is not None and type(succeeded) is not bool)
        ):
            return Answer("invalid")
        self.refresh()
        if which == "last":
            hits = (
                self.matches([action], which)
                if succeeded is None
                else self.outcome_matches(action, which, succeeded)
            )
            match = hits[-1] if hits else None
        else:
            match = self.ordinal_match(
                action, {"first": 1, "second": 2}.get(which, which), succeeded
            )
        if not match:
            return Answer("unknown")
        turn, position = match
        if turn == 0:
            return Answer("unknown")
        after, events = self.game.recall(turn)
        if not 0 <= position < len(events):
            raise ValueError("Missing event at indexed position")
        event = events[position]
        if (
            not isinstance(event, dict)
            or event.get("action") != action
            or (succeeded is not None and event.get("succeeded") is not succeeded)
        ):
            raise ValueError("Event disagrees with index")
        before, _ = self.game.recall(turn - 1)
        changed = sorted(
            k
            for k in before.keys() | after.keys()
            if k not in before or k not in after or dump(before[k]) != dump(after[k])
        )
        value = {
            "before": {k: before[k] for k in changed if k in before},
            "after": {k: after[k] for k in changed if k in after},
            "events": events,
        }
        return Answer("ok", turn, "turn.changes", value, turn, position)

    def _relative_plan(self, selector):
        # Apply the same default outcome to explicit turn distances. An
        # "attempt" still includes failures, as in the base reader.
        match = re.fullmatch(
            rf"(?:I {_ORDER}|(?:the|my) {_ORDER} time I) "
            r"(?:(tried to|failed to|successfully|unsuccessfully) )?([^?]+)",
            selector,
            re.IGNORECASE,
        )
        if not match:
            return super()._relative_plan(selector)
        rank, ordinal, condition, description = match.groups()
        which = rank or ordinal
        plan = self._command_plan(which, description)
        if "status" not in plan:
            plan["occurrence"] = _rank(which)
            self._bind_outcome(plan, condition)
        return plan

    @staticmethod
    def _bind_outcome(plan, condition):
        condition = (condition or "").casefold()
        if condition not in ("try to", "tried to"):
            plan["succeeded"] = condition not in (
                "fail to",
                "failed to",
                "unsuccessfully",
            )

    def _event_question(self, question):
        """Bind the requested field, occurrence and outcome outside the model."""
        question = re.sub(
            rf"^(when did I|.+? (?:when|before|after) I) (.+) for the {_ORDER} time\??$",
            r"\1 \3 \2?",
            question.strip(),
            flags=re.IGNORECASE,
        )
        match = re.fullmatch(
            rf"when did I {_ORDER} (?:(try to|fail to|successfully) )?([^?]+)\??",
            question,
            re.IGNORECASE,
        )
        if match:
            return "event.action", *match.groups(), 0
        # An event's resulting state lives on its turn. "Right after" is
        # distinct from "one turn after", which uses the distance parser.
        match = re.fullmatch(
            rf"(.+?) (?:(?:(?:right|just|immediately) )?(before|after) )?"
            rf"(?:(when )?I {_ORDER}|the {_ORDER} time I) "
            r"(?:(tried to|failed to|successfully|unsuccessfully) )?([^?]+)\??",
            question,
            re.IGNORECASE,
        )
        if not match:
            return None
        field, direction, when, rank, ordinal, condition, description = match.groups()
        if rank and bool(direction) == bool(when):
            return None
        offset = -1 if (direction or "").casefold() == "before" else 0
        if field.casefold() == "what changed":
            path = "turn.changes"
        else:
            path = next(
                (
                    name
                    for name, pattern in _TURN_FIELDS.items()
                    if re.fullmatch(pattern, field, re.IGNORECASE)
                ),
                None,
            )
            location = re.fullmatch(
                r"(?:what|which) (?:items|objects|things) were (?:lying )?(?:in|at) (?:the )?(\w+)",
                field,
                re.IGNORECASE,
            )
            if location and location[1].casefold() in self.locations:
                path = "state.world." + location[1].casefold()
            if path is None:
                path = self._inventory_target(field, exact=True)
            if path is None:
                return None
        if direction and path and not path.startswith("state."):
            # We only have state snapshots on either side of the event.
            path = None
        return path, rank or ordinal, condition, description, offset

    def _command_plan(self, which, description):
        def choose(prompt):
            return qwen(self.command_guide + "\n" + prompt)

        transfer = re.fullmatch(
            r"(pick up|take|drop) (?:the |a |my )?(\w+)", description.casefold()
        )
        if which.casefold() != "last" and _rank(which) is None:
            return {"status": "invalid"}
        if transfer:
            command = ("drop " if transfer[1] == "drop" else "take ") + transfer[2]
            if command in self.actions:
                return {"concept": command, "plan_tokens": 0}
            return {"status": "invalid"}
        return _plan_action(which, description, self.actions, choose)

    def condition(self, **rule):
        return video_changes.condition(self, **rule)

    def trace(self, question, *, span=False):
        from .fact_client import trace_change

        if span:
            self.refresh()
            return trace_change(self, question, span=span)
        plan = video_changes.parse(self, question)
        if plan is None:
            self.refresh()
            return trace_change(self, question)
        if not plan:
            return {"status": "unknown"}, plan, 0
        try:
            return self.fact(**plan), plan, 0
        except ValueError:
            return {"status": "invalid"}, plan, 0

    def fact(
        self,
        *,
        field,
        change=None,
        occurrence=None,
        since=None,
        through=None,
        span=False,
        turn=None,
        action=None,
        succeeded=None,
        offset=0,
    ):
        try:
            if span is not False:
                return video_changes.interval(
                    self,
                    field,
                    span,
                    turn,
                    action,
                    change,
                    occurrence,
                    succeeded,
                    offset,
                    since,
                    through,
                )
            if (
                turn is not None
                or action is not None
                or succeeded is not None
                or offset
            ):
                raise ValueError("Expected a change selector")
            return video_changes.lookup(self, field, change, occurrence, since, through)
        except (KeyError, TypeError):
            return {"status": "unknown"}

    @cached_property
    def quote_index(self):
        return QuoteIndex()

    def remember(self, description):
        from .video_recall import remember

        return remember(self, description, partial(qwen, limit=1024))

    def find_event(self, where, which="unique"):
        return find_event(self, where, which)

    def ask(self, question):
        report = ask_find(self, question, qwen)
        if report is not None:
            return report
        report = ask_quote(self, question, qwen)
        if report is not None:
            return report
        report = video_changes.ask_change(self, question)
        if report is not None:
            return report
        report = ask_turns(self, question, qwen)
        if report is not None:
            return report
        parsed = self._event_question(question)
        if parsed is None or not self.actions:
            return super().ask(question)
        field, which, condition, description, offset = parsed
        if not field:
            status = "invalid" if field is None else "unknown"
            return {"answer": asdict(Answer(status)), "plan": None, "tokens": 0}

        selector = (
            which.lower()
            if which.lower() in ("first", "second", "last")
            else _rank(which)
        )
        plan = self._command_plan(which, description)
        if "status" in plan:
            return {
                "answer": asdict(Answer("invalid")),
                "plan": None,
                "tokens": plan.get("plan_tokens", 0),
            }
        query = {
            "terms": [plan["concept"]],
            "which": selector,
            "field": field,
            "offset": offset,
        }
        self._bind_outcome(query, condition)
        if field == "turn.changes":
            answer = self.transition(
                plan["concept"], query["which"], query.get("succeeded")
            )
        else:
            answer = self.lookup(query)
        return {"answer": asdict(answer), "plan": query, "tokens": plan["plan_tokens"]}
