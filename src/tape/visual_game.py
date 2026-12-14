"""The Bell Below on a dedicated hybrid stream, with one observation per turn."""

import json
import re
import secrets
import sqlite3
import threading
from array import array
from bisect import bisect_left, bisect_right
from contextlib import closing, contextmanager
from functools import cached_property, lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import change_pages, stream
from .event_index import EventIndex
from .live import LiveTape, _unpack_zstd, _verify
from .recall import Reader, _occurrence_plan, fields
from .stream import _inspect_record

_APPLICATION = int.from_bytes(b"TBV1", "big")
REFERENCE_BOX = (544, 144, 896, 352)
_QUESTION = "What four digits appeared below REFERENCE"


@lru_cache
def font(size, bold=False):
    return ImageFont.truetype(
        "/System/Library/Fonts/Supplemental/Arial" + (" Bold" if bold else "") + ".ttf",
        size,
    )


def panel(i, row, code):
    state, events = row
    player = state["player"]
    image = Image.new("RGB", (960, 576), "#121a2a")
    d = ImageDraw.Draw(image)
    d.text(
        (52, 44),
        f"THE BELL BELOW     /     TURN {i}",
        font=font(31, True),
        fill="#87cfef",
    )
    d.text((52, 124), player["location"].upper(), font=font(56, True))
    d.text(
        (52, 220),
        f"HP   {player['hp']} / {player['max_hp']}     GOLD   {player['gold']}",
        font=font(28),
    )
    d.text((52, 292), events[0]["action"] if events else "start", font=font(34, True))
    d.rounded_rectangle((534, 122, 910, 363), radius=18, fill="#f2f2fa")
    d.text((588, 157), "REFERENCE", font=font(32, True), fill="#455175")
    d.text((588, 213), code, font=font(106, True), fill="#121a2a")
    if events:
        d.text((52, 440), events[0]["outcome"], font=font(23))
    return image


def _checksum(turn, digits):
    return sha256(f"{turn}/{digits}".encode()).hexdigest()


_STATUS_PAGE = 512
_CODE_PAGE = 3072
# Stable on-disk identifiers, independent of the order of the command menu.
_CODES = {
    name: 3 * i
    for i, name in enumerate(
        (
            "start",
            "go inn",
            "go well",
            "go vault",
            "take key",
            "take coin",
            "take bell",
            "drop key",
            "drop coin",
            "drop bell",
            "drink",
            "buy potion",
            "unlock",
            "promise",
            "decline",
            "ring",
            "look",
            "unknown",
        )
    )
}


def _append_turns(turns, suffix):
    """Append sorted turn numbers, widening once before a short would overflow."""
    if turns is None:
        turns = array("H")
    if len(suffix):
        if turns.typecode == "H" and suffix[-1] > 65535:
            turns = array("Q", turns)
        turns.frombytes(suffix.astype(turns.typecode, copy=False).tobytes())
    return turns


class _CodeIndex:
    """One byte per turn, with sorted positions built on demand for each filter."""

    def __init__(self):
        self.data = bytearray()
        self.positions = {}

    def _get(self, action, status):
        key = (action, status)
        start, turns = self.positions.get(key, (0, None))
        if start == len(self.data):
            return turns
        if start and turns is None:
            return None
        base = _CODES[action]
        if status is not None and self.data.find(bytes([base + 2]), start) >= 0:
            turns = None
        else:
            codes = np.frombuffer(self.data, dtype=np.uint8, offset=start)
            mask = (
                (codes // 3 == base // 3)
                if status is None
                else (codes == base + status)
            )
            found = np.flatnonzero(mask).astype(np.uint64, copy=False)
            if start:
                found += start
            turns = _append_turns(turns, found)
        self.positions[key] = (len(self.data), turns)
        return turns

    def count(self, action, status, lo, hi):
        turns = self._get(action, status)
        if turns is None:
            return None
        if lo == 0 and hi == len(self.data) - 1:
            return len(turns)
        return bisect_right(turns, hi) - bisect_left(turns, lo)

    def occurrence(self, action, number, status):
        turns = self._get(action, status)
        if turns is None or not 1 <= number <= len(turns):
            return None
        return int(turns[number - 1]), 0

    def update(self, tape, through):
        if through > len(self.data):
            self.data.extend(tape.codes(len(self.data), through))


def _digest(start, labels):
    return sha256(start.to_bytes(8, "little") + labels).digest()


def _labels(db, start, length, table, *, growing=False):
    row = db.execute(
        f"SELECT labels,digest FROM {table} WHERE start=?", (start,)
    ).fetchone()
    if (
        row is None
        or (
            len(row[0]) != length
            and not (growing and length < len(row[0]) <= _STATUS_PAGE)
        )
        or _digest(start, row[0]) != row[1]
    ):
        raise ValueError("Invalid visual outcome page")
    return row[0]


class _VisualTape(LiveTape):
    """Commit one outcome per turn in the same transaction as the memory."""

    read_only = False
    status_pages = False
    coded = False
    change_pages_enabled = False
    change_tail = (None, None)

    def _insert(self, agent, tags, stamp, raw, digest):
        key = super()._insert(agent, tags, stamp, raw, digest)
        if key != stamp + 1 or agent != "dm":
            raise ValueError("Inconsistent visual turn")
        if self.status_pages or self.change_pages_enabled:
            value = json.loads(raw)
        if self.change_pages_enabled:
            change_pages.append(self, stamp, value["state"])
        if self.status_pages:
            events = value["events"]
            if len(events) > 1:
                raise ValueError("Expected at most one visual event")
            action = events[0]["action"] if events else "start"
            if (
                len(tags) != 1
                or (
                    self._interned
                    and self.db.execute(
                        "SELECT concept FROM tag_names WHERE id=?", (tags[0],)
                    ).fetchone()[0]
                    != action
                )
                or (not self._interned and action not in tags)
            ):
                raise ValueError("Inconsistent action tag")
            status = events[0].get("succeeded") if events else None
            table = "visual_codes" if self.coded else "visual_status"
            width = _CODE_PAGE if self.coded else _STATUS_PAGE
            start = stamp - stamp % width
            previous = (
                _labels(self.db, start, stamp - start, table) if stamp > start else b""
            )
            code = int(status) if type(status) is bool else 2
            if self.coded:
                code += _CODES[action]
            labels = previous + bytes([code])
            self.db.execute(
                f"INSERT OR REPLACE INTO {table} VALUES(?,?,?)",
                (start, labels, _digest(start, labels)),
            )
        return key

    def codes(self, since, end):
        with self.cv:
            self._check()
            if not 0 <= since <= end <= self.last:
                raise ValueError("Invalid outcome bounds")
            first = since - since % _CODE_PAGE
            data = bytearray()
            rows = self.db.execute(
                "SELECT start,labels,digest FROM visual_codes WHERE start>=? AND start<? ORDER BY start",
                (first, end),
            )
            for start, labels, digest in rows:
                length = min(_CODE_PAGE, self.last - start)
                if (
                    start != first + len(data)
                    or not length <= len(labels) <= _CODE_PAGE
                    or (not self.read_only and len(labels) != length)
                    or _digest(start, labels) != digest
                ):
                    raise ValueError("Invalid visual outcome page")
                data.extend(labels)
            if first + len(data) < end:
                raise ValueError("Missing visual outcome page")
            return data[since - first : end - first]

    def outcome_rows(self, action, since, through):
        """Read action outcomes from codes or the older tag and status layout."""
        if self.coded:
            base = _CODES[action]
            return [
                (i, (False, True, None)[code - base])
                for i, code in enumerate(self.codes(since, through + 1), since)
                if base <= code < base + 3
            ]
        with self.cv:
            self._check()
            rows = self.db.execute(
                "SELECT stamp FROM tag_lookup WHERE concept=? AND stamp BETWEEN ? AND ? ORDER BY stamp",
                (action, since, through),
            )
            result = []
            start = -1
            for (turn,) in rows:
                base = turn - turn % _STATUS_PAGE
                if base != start:
                    start = base
                    labels = _labels(
                        self.db,
                        start,
                        min(_STATUS_PAGE, self.last - start),
                        "visual_status",
                        growing=self.read_only,
                    )
                code = labels[turn - start]
                result.append((turn, None if code == 2 else bool(code)))
            return result


class _VisualSnapshot(_VisualTape):
    """Read the committed prefix of an append-only visual campaign without a writer."""

    read_only = True

    def __init__(self, path, through):
        self.cv = threading.Condition()
        self.closed = False
        self.error = None
        self.codec = "hybrid"
        self.keep = None
        self.db = sqlite3.connect(
            Path(path).resolve().as_uri() + "?mode=ro",
            uri=True,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            self.db.row_factory = sqlite3.Row
            if self.db.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION:
                raise ValueError("Expected a dedicated Bell Below visual campaign")
            self.stream_id, self.last, self.pending = self._head(through)
            self._limit = self.last
            # Every view uses the same bound. SQLite evaluates the scalar
            # subquery once per statement, including on cached prepared SQL.
            self.db.create_function("visible_id", 0, lambda: self._limit)
            self._interned = any(
                r["name"] == "topic" for r in self.db.execute("PRAGMA table_info(tags)")
            )
            # Shadow only the connection's reads. No transaction spans model inference.
            for table in ("memories", "pictures", "staging"):
                self.db.execute(
                    f"CREATE TEMP VIEW {table} AS SELECT * FROM main.{table} WHERE id<=(SELECT visible_id())"
                )
            source = (
                "SELECT n.concept,t.memory,t.stamp FROM tags t JOIN tag_names n ON n.id=t.topic"
                if self._interned
                else "SELECT concept,memory,stamp FROM tags"
            )
            self.db.execute(
                f"CREATE TEMP VIEW tag_lookup AS {source} WHERE memory<=(SELECT visible_id())"
            )
            self.db.execute("PRAGMA query_only=ON")
        except BaseException:
            self.db.close()
            raise

    def _head(self, through):
        if through is not None and (
            type(through) is not int or not 0 <= through < 2**63 - 1
        ):
            raise ValueError("Expected a nonnegative recorded turn")
        # Read identity, newest commit and staged count in one SQLite snapshot.
        row = self.db.execute(
            """
            SELECT name,(SELECT coalesce(max(id),0) FROM main.memories),
                (SELECT count(*) FROM main.memories WHERE segment IS NULL AND id<=?)
            FROM main.stream_identity WHERE singleton=1
            """,
            (through + 1 if through is not None else 2**63 - 1,),
        ).fetchone()
        if row is None:
            raise ValueError("Missing stream identity")
        identity, last, pending = row
        if through is not None:
            if through >= last:
                raise IndexError(through)
            last = through + 1
        return identity, last, pending

    def advance(self, through):
        with self.cv:
            self._check()
            identity, end, pending = self._head(through)
            if identity != self.stream_id or end < self.last:
                raise ValueError("Expected the same campaign and a forward turn")
            added = end - self.last
            if added:
                count = self.db.execute(
                    "SELECT count(*) FROM main.memories WHERE id>? AND id<=?",
                    (self.last, end),
                ).fetchone()[0]
                if count != added:
                    raise ValueError("Missing visual turns")
                # Validate the newest record before publishing the new bound.
                self._limit = end
                try:
                    record = self.recall(end)
                    _check_turn(record, end - 1)
                except BaseException:
                    self._limit = self.last
                    raise
                self.last = end
            self.pending = pending
            return added

    def concepts(self):
        with self.cv:
            self._check()
            return [
                r[0]
                for r in self.db.execute(
                    "SELECT DISTINCT concept FROM tag_lookup ORDER BY concept LIMIT 50"
                )
            ]

    def _readonly(self, *args, **kwargs):
        raise PermissionError("Read-only visual campaign")

    put = put_many = put_clip = flush = _readonly

    def close(self):
        with self.cv:
            self.closed = True
            self.db.close()


def _writer(path):
    # Avoid adding stream tables to an existing journal or another app's file.
    with closing(sqlite3.connect(path)) as db:
        if db.execute("PRAGMA page_count").fetchone()[0] == 0:
            db.execute("PRAGMA auto_vacuum=FULL")
            db.execute(f"PRAGMA application_id={_APPLICATION}")
        elif db.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION:
            raise ValueError("Expected a dedicated Bell Below visual campaign")
    return _VisualTape(
        path,
        codec="hybrid",
        exact_box=REFERENCE_BOX,
        max_segments=None,
        batch_size=16,
        max_delay=60,
    )


@contextmanager
def visual_game(path, *, read_only=False, through=None):
    """Read-only agents can pin an inclusive turn and advance between requests."""
    if through is not None and not read_only:
        raise ValueError("A turn boundary requires read-only mode")
    with _VisualSnapshot(path, through) if read_only else _writer(path) as tape:
        with tape.cv:
            if not tape.last and not read_only:
                tape.db.execute(
                    "CREATE TABLE IF NOT EXISTS visual_codes(start INTEGER PRIMARY KEY, labels BLOB NOT NULL, digest BLOB NOT NULL)"
                )
                tape.db.execute(
                    "CREATE TABLE IF NOT EXISTS visual_changes_v1(start INTEGER PRIMARY KEY, data BLOB NOT NULL, digest BLOB NOT NULL)"
                )
            tables = {
                r[0]
                for r in tape.db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('visual_codes','visual_status','visual_changes_v1')"
                )
            }
            tape.coded = "visual_codes" in tables
            tape.status_pages = tape.coded or "visual_status" in tables
            tape.change_pages_enabled = "visual_changes_v1" in tables
        game = VisualGame(tape)
        if len(game):
            game.recall(len(game) - 1)
        yield game


def _check_turn(record, turn):
    if (
        record["time_ms"] != turn
        or record["agent"] != "dm"
        or not record["has_picture"]
    ):
        raise ValueError("Inconsistent visual campaign")


class VisualGame:
    def __init__(self, tape):
        self.tape = tape
        self.rows = self

    @cached_property
    def reader(self):
        return VisualReader(self)

    def __len__(self):
        return self.tape.last

    def advance(self, through=None):
        """Expose new committed turns, keeping the current reader and its indexes."""
        if not self.tape.read_only:
            raise ValueError("Only read-only campaigns can advance")
        return self.tape.advance(through)

    def _read(self, turn):
        if type(turn) is not int or not 0 <= turn < len(self):
            raise IndexError(turn)
        record = self.tape.recall(turn + 1)
        _check_turn(record, turn)
        return record

    def recall(self, turn):
        value = self._read(turn)["value"]
        return [value["state"], value["events"]]

    def _transition(self, turn):
        """Read the evidence for one transition, sharing any common segment."""
        tape = self.tape
        with tape.cv:
            tape._check()
            if type(turn) is not int or not 1 <= turn < len(self):
                raise IndexError(turn)
            # Most adjacent turns share one sealed segment. Fetch both frame
            # references and one payload in a single bounded statement.
            row = tape.db.execute(
                """SELECT s.data,s.count,a.frame,b.frame,a.digest,b.digest
                   FROM memories a JOIN memories b ON b.id=a.id+1 AND b.segment=a.segment
                   JOIN segments s ON s.id=a.segment
                   WHERE a.id=? AND a.time_ms=a.id-1 AND b.time_ms=b.id-1
                     AND a.agent='dm' AND b.agent='dm' AND s.codec='zstd'
                     AND EXISTS(SELECT 1 FROM pictures WHERE id=a.id)
                     AND EXISTS(SELECT 1 FROM pictures WHERE id=b.id)""",
                (turn,),
            ).fetchone()
            if row is None:
                # Staged turns and clip boundaries use the regular page decoder.
                rows = tape.db.execute(
                    tape._SELECT + "m.id BETWEEN ? AND ? ORDER BY m.id",
                    (turn, turn + 1),
                ).fetchall()
                if len(rows) != 2:
                    raise ValueError("Missing transition evidence")
                captured = tape._capture(rows, include_tags=False)
        if row is not None:
            data, n, i, j, previous, current = row
            if not 0 <= i < j < n or j != i + 1:
                raise ValueError("Invalid adjacent frames")
            frames = _unpack_zstd(data, n)
            _verify(frames[i], previous)
            _verify(frames[j], current)
            before, after = json.loads(frames[i]), json.loads(frames[j])
            return before["state"], after["state"], after["events"]
        before, after = tape._read_page(captured, None)
        _check_turn(before, turn - 1)
        _check_turn(after, turn)
        return (
            before["value"]["state"],
            after["value"]["state"],
            after["value"]["events"],
        )

    def __getitem__(self, turn):
        return self.recall(turn)

    @staticmethod
    def card(turn, state, events):
        digits = f"{secrets.randbelow(10000):04d}"
        action = events[0]["action"] if events else "start"
        return (
            turn,
            {
                "state": state,
                "events": events,
                "reference_checksum": _checksum(turn, digits),
            },
            [action],
            panel(turn, [state, events], digits),
        )

    def record(self, state, events):
        if getattr(self.tape, "read_only", False):
            raise PermissionError("Read-only visual campaign")
        turn, value, tags, image = self.card(len(self), state, events)
        self.tape.put(value, agent="dm", concepts=tags, time_ms=turn, image=image)

    def save_card(self, turn, path):
        record = self._read(turn)
        buf = BytesIO()
        self.tape.picture(record["id"]).save(buf, format="PNG")
        with path.open("xb") as f:
            f.write(buf.getvalue())

    def reference(self, selector, actions):
        """Return the matched event and only a verified transcription."""
        if re.fullmatch(r"[0-9]{1,18}", selector):
            try:
                record = self._read(int(selector))
            except IndexError:
                return {"status": "missing"}
        else:
            plan = _occurrence_plan(selector, actions, stream.qwen)
            if "status" in plan:
                return {"status": plan["status"]}
            action, rank = plan["concept"], plan["occurrence"]
            if "succeeded" in plan:
                reader = self.reader
                reader.refresh()
                status = plan["succeeded"]
                total = reader._count_range(action, 0, len(self) - 1, status)
                if total is None:
                    return {"status": "unknown"}
                if not total or (rank is not None and rank > total):
                    return {"status": "missing"}
                turn, _ = reader.ordinal_match(action, rank or total, status)
                record = self._read(turn)
                if record["value"]["events"][0].get("succeeded") is not status:
                    raise ValueError("Inconsistent outcome index")
            else:
                try:
                    record = self.tape.recall(concept=action, occurrence=rank)
                except KeyError:
                    return {"status": "missing"}
            if record["concepts"] != [action]:
                raise ValueError("Inconsistent action tag")
        turn = record["time_ms"]
        value = record["value"]
        action = value["events"][0]["action"] if value["events"] else "start"
        if (
            record["id"] != turn + 1
            or record["agent"] != "dm"
            or record["concepts"] != [action]
        ):
            raise ValueError("Inconsistent observation index")
        result = _inspect_record(self.tape, _QUESTION + "?", record, box=REFERENCE_BOX)
        answer = {"turn": turn, "action": action, "status": result["status"]}
        if result["status"] == "observed":
            digits = result["reply"].strip()
            if (
                re.fullmatch(r"[0-9]{4}", digits)
                and _checksum(turn, digits) == value["reference_checksum"]
            ):
                answer.update(status="verified", reference=digits)
            else:
                answer["status"] = "unverified"
        return answer


class _Changes:
    """Index actual state differences, including changes from non-inventory commands."""

    def __init__(self):
        self.previous = None
        self.next_turn = 0
        self.positions = {}
        # Entry zero is the initial state, followed by one byte per count change.
        self.locations = bytearray(1)
        self.vault_states = {}
        self.counts = {field: bytearray(1) for field in change_pages.ITEMS}

    def quantity(self, game, field, pos, turn):
        counts = self.counts[field]
        if counts[pos]:
            return counts[pos] - 1
        value = change_pages.value(game.recall(turn)[0], field)
        if value < 255:
            counts[pos] = value + 1
        return value

    def vault_before(self, game, vault, attempts):
        turns = self.positions.get(("state.vault_open", "any"), ())
        pos = np.searchsorted(np.asarray(turns, dtype=np.uint64), attempts, side="left")
        slots, inverse = np.unique(pos, return_inverse=True)
        for slot in slots:
            if slot not in self.vault_states:
                turn = turns[slot - 1] if slot else 0
                opened = game.recall(turn)[0]["vault_open"]
                if type(opened) is not bool:
                    raise ValueError("Invalid vault state")
                self.vault_states[slot] = opened
        return np.array([self.vault_states[s] is vault for s in slots], dtype=bool)[
            inverse
        ]

    def at_place(self, game, place, attempts):
        turns = self.positions.get((change_pages.LOCATION, "any"), ())
        pos = np.searchsorted(np.asarray(turns, dtype=np.uint64), attempts, side="left")
        codes = np.frombuffer(self.locations, dtype=np.uint8)
        missing = pos[codes[pos] == 0]
        for slot in np.unique(missing):
            turn = turns[slot - 1] if slot else 0
            actual = game.recall(turn)[0]["player"]["location"]
            # 255 is a known location outside the dungeon menu.
            codes[slot] = change_pages.PLACES.get(actual, 255)
        return codes[pos] == change_pages.PLACES[place]

    def held_before(self, game, field, turns, attempts):
        # Left insertion excludes changes caused by an attempt itself.
        pos = np.searchsorted(np.asarray(turns, dtype=np.uint64), attempts, side="left")
        encoded = np.frombuffer(self.counts[field], dtype=np.uint8)[pos]
        present = encoded > 1
        unknown = encoded == 0
        if unknown.any():
            # Resolve each missing or oversized count once, including legacy saves.
            slots, inverse = np.unique(pos[unknown], return_inverse=True)
            values = [
                self.quantity(game, field, slot, turns[slot - 1] if slot else 0) > 0
                for slot in slots
            ]
            present[unknown] = np.asarray(values)[inverse]
        return present

    def update(self, tape, end):
        if self.next_turn >= end:
            return
        if tape.change_pages_enabled:
            masks = change_pages.read(tape, self.next_turn, end)
            for key, bit in change_pages.BITS.items():
                hits = np.flatnonzero(masks & bit)
                if len(hits):
                    if key[0] in self.counts and key[1] == "any":
                        encoded = (masks[hits] >> change_pages.COUNT_SHIFT).astype(
                            np.uint8
                        )
                        self.counts[key[0]].extend(encoded.tobytes())
                    if key == (change_pages.LOCATION, "any"):
                        moved = masks[hits]
                        places = (moved >> change_pages.COUNT_SHIFT).astype(np.uint8)
                        places[(moved & change_pages.ITEM_BITS) != 0] = 0
                        self.locations.extend(places.tobytes())
                    self.positions[key] = _append_turns(
                        self.positions.get(key), hits + self.next_turn
                    )
            self.next_turn = end
            return
        while self.next_turn < end:
            page = tape.catch_up(
                cursor={
                    "stream": tape.stream_id,
                    "after": self.next_turn,
                    "through": end,
                    "concept": None,
                    "fields": ["state"],
                },
                limit=64,
            )
            if page["status"] != "ok" or not page["records"]:
                raise ValueError("Missing campaign history")
            for record in page["records"]:
                turn = self.next_turn
                _check_turn(record, turn)
                current = change_pages.project(record["value"]["state"])
                if self.previous is not None:
                    for path in change_pages.PATHS:
                        old, new = self.previous[path], current[path]
                        if type(old) is type(new) and old == new:
                            continue
                        self.add(path, "any", turn)
                        if path == change_pages.LOCATION:
                            self.locations.append(change_pages.PLACES.get(new, 255))
                        if path in self.counts:
                            self.counts[path].append(new + 1 if new < 255 else 0)
                        if type(old) is int and type(new) is int:
                            self.add(
                                path, "increase" if new > old else "decrease", turn
                            )
                self.previous = current
                self.next_turn += 1

    def add(self, path, kind, turn):
        key = (path, kind)
        if key not in self.positions:
            self.positions[key] = array("Q")
        self.positions[key].append(turn)


class VisualReader(Reader):
    """Use the Bell Below schema and the stream's one action tag per turn."""

    def __init__(self, game):
        from .play import ACTIONS, COMMAND_GUIDE, INVENTORY_ITEMS, START

        super().__init__(
            game,
            ACTIONS[:-1],
            inventory_items=INVENTORY_ITEMS,
            command_guide=COMMAND_GUIDE,
            locations=START["world"],
        )
        self._inventory_schema()
        self.paths.update(path for path, _ in fields(START, "state"))
        self._outcomes = (
            _CodeIndex()
            if getattr(game.tape, "coded", False) and game.tape.status_pages
            else EventIndex()
        )
        self._changes = _Changes()
        self._holding_ranges = {}
        self._filtered_actions = {}
        self._cursors = {}
        self._loaded = {}

    def refresh(self):
        if self.indexed == self.game.tape.last:
            return
        self.indexed = len(self.game)
        if self.indexed > 1:
            self.paths.update(
                (
                    "event.player",
                    "event.action",
                    "event.succeeded",
                    "event.outcome",
                    "event.source_turn",
                    "event.source_event",
                )
            )

    def _change(self, field, change, occurrence, since, through):
        if (
            not isinstance(change, str)
            or (field, change) not in change_pages.BITS
            or (
                occurrence not in (None, "first", "last")
                and not (type(occurrence) is int and 1 <= occurrence < 2**63)
            )
        ):
            raise ValueError("Invalid change filter")
        lo = 0 if since is None else since
        hi = self.indexed - 1 if through is None else through
        if not 0 <= lo <= hi < self.indexed:
            return {"status": "unknown"}
        turn = self._change_turn(field, change, occurrence, lo, hi)
        if isinstance(turn, str):
            return {"status": turn}
        return self._evidence(turn, field)

    def _change_turn(self, field, change, occurrence, lo, hi):
        self._changes.update(self.game.tape, hi + 1)
        turns = self._changes.positions.get((field, change), ())
        start = bisect_left(turns, lo)
        end = bisect_right(turns, hi)
        if occurrence is None and end - start > 1:
            return "ambiguous"
        pos = (
            end - 1
            if occurrence == "last"
            else start + (occurrence if type(occurrence) is int else 1) - 1
        )
        if not start <= pos < end:
            return "unknown"
        return turns[pos]

    def _evidence(self, turn, field):
        before, after, events = self.game._transition(turn)
        return {
            "status": "ok",
            "field": field,
            "turn": turn,
            "id": turn + 1,
            "before": change_pages.value(before, field),
            "value": change_pages.value(after, field),
            "events": events,
        }

    def _possession(self, answer, turns, i):
        """Walk only item count changes. Stop at the first zero crossing each way."""
        field = answer["field"]
        held = answer["value"] > 0

        def boundary(indices, backward):
            for pos in indices:
                change = self._evidence(turns[pos], field)
                previous, current = change["before"], change["value"]
                if ((current if backward else previous) > 0) != held:
                    raise ValueError("Inconsistent inventory change history")
                if (previous > 0) != (current > 0):
                    return pos, {
                        k: change[k] for k in ("turn", "before", "value", "events")
                    }
            return (-1 if backward else len(turns)), None

        # Remember just one interval of change indices per item, never events.
        # Re-read its edges so newly visible turns can close an ongoing interval.
        left, right = self._holding_ranges.get(field, (i, i))
        if not left <= i <= right:
            left = right = i
        a, entered = boundary(range(left - 1, -1, -1), True)
        b, exited = boundary(range(right, len(turns)), False)
        self._holding_ranges[field] = (a + 1, b)
        start = entered["turn"] if entered else 0
        end = exited["turn"] - 1 if exited else self.indexed - 1
        answer["span"] = {
            "held": held,
            "start": start,
            "end": end,
            "turns": end - start + 1,
            "ongoing": exited is None,
            "entered": entered,
            "exited": exited,
        }
        return answer

    def _span(self, answer, mode):
        """Maximal contiguous run of the selected value in this visible prefix."""
        if answer["status"] != "ok":
            return answer
        self._changes.update(self.game.tape, self.indexed)
        turns = self._changes.positions.get((answer["field"], "any"), ())
        i = bisect_right(turns, answer["turn"])
        if mode == "possession":
            return self._possession(answer, turns, i)
        start = turns[i - 1] if i else 0
        ongoing = i == len(turns)
        end = self.indexed - 1 if ongoing else turns[i] - 1
        answer["span"] = {
            "start": start,
            "end": end,
            "turns": end - start + 1,
            "ongoing": ongoing,
        }
        return answer

    def condition(self, *, field, kind, since, through):
        """Check a condition on every turn of an inclusive visible range."""
        allowed = (
            change_pages.PATHS_SET if kind == "unchanged" else self.inventory_paths
        )
        if (
            kind not in ("held", "absent", "unchanged")
            or not isinstance(field, str)
            or field not in allowed
            or type(since) is not int
            or type(through) is not int
            or not 0 <= since <= through < 2**63
        ):
            raise ValueError("Invalid condition or interval")
        if through >= self.game.tape.last:
            return {"status": "unknown"}
        index = self._changes
        if through >= index.next_turn:
            index.update(self.game.tape, through + 1)
        turns = index.positions.get((field, "any"), ())
        pos = bisect_right(turns, since)
        end = through
        matches = True
        evidence = {}
        if kind == "unchanged":
            if pos < len(turns) and turns[pos] <= through:
                end = turns[pos] - 1
        else:
            initial = index.quantity(self.game, field, pos, since)
            evidence["count_at_start"] = initial
            matches = (initial > 0) == (kind == "held")
            # A change from zero always ends absence. Positive counts may vary
            # without breaking possession, so seek the first change to zero.
            while pos < len(turns) and turns[pos] <= through:
                if (
                    initial == 0
                    or index.quantity(self.game, field, pos + 1, turns[pos]) == 0
                ):
                    end = turns[pos] - 1
                    break
                pos += 1
        evidence["run"] = {"end": end}
        failure = since if not matches else end + 1 if end < through else None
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

    def _inventory_matches(
        self, action, succeeded, item, held, hi, place=None, vault=None
    ):
        """Partition matching attempts by possession immediately before the action."""
        key = (action, succeeded, item, place, vault)
        visible, end, indexed, groups = self._filtered_actions.get(
            key, (0, -1, 0, ((), ()))
        )
        if visible == self.indexed and hi <= end:
            return groups[held]
        self._load_events(action)
        events = self._outcomes
        if isinstance(events, _CodeIndex):
            attempts = events._get(action, succeeded)
            if attempts is None:
                return None
            total = bisect_right(attempts, hi)
        else:
            total = events.count(action, succeeded, 0, hi)
            if total is None:
                return None
            attempts = None
        if indexed < total:
            changes = self._changes
            changes.update(self.game.tape, hi)
            if attempts is None:
                new = np.fromiter(
                    (
                        events.occurrence(action, rank, succeeded)[0]
                        for rank in range(indexed + 1, total + 1)
                    ),
                    dtype=np.uint64,
                )
            else:
                new = np.asarray(attempts)[indexed:total]
            if not new[0]:
                return None
            if place is not None:
                new = new[changes.at_place(self.game, place, new)]
            if vault is not None:
                new = new[changes.vault_before(self.game, vault, new)]
            if item is None:
                present = np.zeros(len(new), dtype=bool)
            else:
                field = "state.inventory." + item
                turns = changes.positions.get((field, "any"), ())
                present = changes.held_before(self.game, field, turns, new)
            if (
                place is None
                and vault is None
                and attempts is not None
                and (not indexed or groups[bool(present[0])] is attempts)
                and np.all(present == present[0])
            ):
                # A constant predicate can share the action's whole turn list.
                groups = ((), attempts) if present[0] else (attempts, ())
            else:
                # An empty tuple marks the unused half of a shared pair. The
                # action list may already extend past our classified prefix,
                # or may have been replaced when it widened.
                if not indexed:
                    groups = (None, None)
                elif any(isinstance(g, tuple) for g in groups):
                    groups = tuple(g[:indexed] if g else None for g in groups)
                groups = (
                    _append_turns(groups[0], new[~present]),
                    _append_turns(groups[1], new[present]),
                )
            indexed = total
        self._filtered_actions[key] = (self.indexed, max(end, hi), indexed, groups)
        return groups[held]

    def fact(
        self,
        *,
        field,
        change=None,
        condition=None,
        before_held=None,
        before_absent=None,
        before_location=None,
        before_vault_open=None,
        span=False,
        turn=None,
        action=None,
        succeeded=None,
        occurrence=None,
        since=None,
        through=None,
        offset=0,
    ):
        """Project one field at a turn or at a ranked action in an inclusive range."""
        self.refresh()
        count = field == "event.count"
        held = before_held is not None
        item = before_held if held else before_absent
        if before_location is not None and (
            not isinstance(before_location, str)
            or before_location not in self.locations
            or action is None
            or condition is not None
            or change is not None
        ):
            raise ValueError("Expected an action and a known pre-action location")
        if before_vault_open is not None and (
            type(before_vault_open) is not bool
            or action is None
            or condition is not None
            or change is not None
        ):
            raise ValueError("Expected an action and a boolean vault filter")
        filtered = (
            item is not None
            or before_location is not None
            or before_vault_open is not None
        )
        if item is not None and (
            (held and before_absent is not None)
            or action is None
            or condition is not None
            or change is not None
            or not isinstance(item, str)
            or item not in self.inventory_items
        ):
            raise ValueError("Expected an action and one pre-action inventory filter")
        if (
            not isinstance(field, str)
            or (type(span) is not bool and span != "possession")
            or (span == "possession" and field not in self.inventory_paths)
            or (span and field not in change_pages.PATHS_SET)
            or not (count or field in self.paths)
            or type(offset) is not int
            or abs(offset) >= 2**63
            or (turn is not None and (type(turn) is not int or not 0 <= turn < 2**63))
            or (
                since is not None and (type(since) is not int or not 0 <= since < 2**63)
            )
            or (
                through is not None
                and (type(through) is not int or not 0 <= through < 2**63)
            )
        ):
            raise ValueError("Invalid field or turn")
        if condition is not None:
            if (
                any(
                    x is not None for x in (turn, action, succeeded, occurrence, change)
                )
                or offset
                or span
            ):
                raise ValueError("Expected condition, field, since and through only")
            return self.condition(
                field=field, kind=condition, since=since, through=through
            )
        if change is not None:
            if (
                turn is not None
                or action is not None
                or succeeded is not None
                or offset
            ):
                raise ValueError(
                    "Change queries require a state field and optional rank or range"
                )
            result = self._change(field, change, occurrence, since, through)
            return self._span(result, span) if span else result
        unknown = {"status": "unknown"}
        if action is None:
            if count or any(
                x is not None for x in (succeeded, occurrence, since, through)
            ):
                raise ValueError("An action is required")
            anchor = self.indexed - 1 if turn is None else turn
        else:
            if (
                turn is not None
                or action not in self.actions
                or (succeeded is not None and type(succeeded) is not bool)
                or (count and (occurrence is not None or offset))
                or (
                    occurrence not in (None, "first", "last")
                    and not (type(occurrence) is int and 1 <= occurrence < 2**63)
                )
            ):
                raise ValueError("Invalid action filter")
            lo = 0 if since is None else since
            hi = self.indexed - 1 if through is None else through
            if not 0 <= lo <= hi < self.indexed:
                return unknown
            if filtered:
                matches = self._inventory_matches(
                    action,
                    succeeded,
                    item,
                    held,
                    hi,
                    before_location,
                    before_vault_open,
                )
                if matches is None:
                    return unknown
                start = bisect_left(matches, lo)
                total = bisect_right(matches, hi) - start
            else:
                total = self._count_range(action, lo, hi, succeeded)
            if total is None:
                return unknown
            if count:
                return {
                    "status": "ok",
                    "field": field,
                    "since": lo,
                    "through": hi,
                    "value": total,
                }
            if occurrence is None and total > 1:
                return {"status": "ambiguous"}
            rank = (
                total
                if occurrence == "last"
                else 1
                if occurrence in (None, "first")
                else occurrence
            )
            if not total or rank > total:
                return unknown
            if filtered:
                anchor = matches[start + rank - 1]
            else:
                skipped = self._count_range(action, 0, lo - 1, succeeded) if lo else 0
                hit = self.ordinal_match(action, skipped + rank, succeeded)
                if hit is None or not lo <= hit[0] <= hi:
                    raise RuntimeError("Inconsistent action index")
                anchor = hit[0]
        target = anchor + offset
        if not (0 <= anchor < self.indexed and 0 <= target < self.indexed):
            return unknown
        if action is not None:
            row = self.game.recall(anchor)
            events = row[1]
            if (
                len(events) != 1
                or events[0]["action"] != action
                or (
                    succeeded is not None
                    and events[0].get("succeeded") is not succeeded
                )
            ):
                raise RuntimeError("Inconsistent action index")
        if action is None or target != anchor:
            row = self.game.recall(target)
        if field.startswith("event.") and not row[1]:
            return unknown
        answer = self._resolve_row(row, target, field, target if row[1] else None, 0)
        if answer.status != "ok":
            return {"status": answer.status}
        result = {
            "status": "ok",
            "field": field,
            "anchor": anchor,
            "turn": target,
            "id": target + 1,
            "value": answer.value,
        }
        return self._span(result, span) if span else result

    def _load_events(self, action):
        """Index this action’s outcomes, or words from all actions for a text search."""
        tape = self.game.tape
        if action is not None and isinstance(self._outcomes, _CodeIndex):
            self._outcomes.update(tape, self.indexed)
            return
        if action is not None and getattr(tape, "status_pages", False):
            since = self._loaded.get(action, 0)
            if since < self.indexed:
                for turn, status in tape.outcome_rows(action, since, self.indexed - 1):
                    self._outcomes.add(turn, 0, action, status)
                self._loaded[action] = self.indexed
            return
        cursor = self._cursors.get(action)
        while cursor is None or cursor["after"] < self.indexed:
            page = (
                tape.catch_up(cursor=cursor, limit=64)
                if cursor
                else tape.catch_up(concept=action, fields=["events"], limit=64)
            )
            if page["status"] != "ok" or page["truncated"]:
                raise ValueError("Incomplete visual history")
            records = page["records"]
            for row in records:
                events = row["value"]["events"]
                if (
                    row["id"] != row["time_ms"] + 1
                    or row["agent"] != "dm"
                    or (
                        action is not None
                        and (len(events) != 1 or events[0]["action"] != action)
                    )
                ):
                    raise ValueError("Inconsistent action index")
            for row in records:
                for pos, event in enumerate(row["value"]["events"]):
                    if action is None:
                        self._index_words(row["time_ms"], pos, event)
                    else:
                        self._outcomes.add(
                            row["time_ms"], pos, action, event.get("succeeded")
                        )
            cursor = self._cursors[action] = page["cursor"]

    def _count_filtered(
        self, action, since, through, succeeded, item, held, place, vault
    ):
        turns = self._inventory_matches(
            action, succeeded, item, held, through, place, vault
        )
        if turns is None:
            return None
        return bisect_right(turns, through) - bisect_left(turns, since)

    def _count_range(self, action, since, through, succeeded):
        if succeeded is not None or isinstance(self._outcomes, _CodeIndex):
            self._load_events(action)
            return self._outcomes.count(action, succeeded, since, through)
        tape = self.game.tape
        with tape.cv:
            tape._check()
            return tape.db.execute(
                "SELECT count(*) FROM tag_lookup WHERE concept=? AND stamp BETWEEN ? AND ?",
                (action, since, through),
            ).fetchone()[0]

    def ordinal_match(self, action, number, succeeded):
        if succeeded is not None or isinstance(self._outcomes, _CodeIndex):
            self._load_events(action)
            return self._outcomes.occurrence(action, number, succeeded)
        tape = self.game.tape
        with tape.cv:
            tape._check()
            row = tape.db.execute(
                "SELECT stamp FROM tag_lookup WHERE concept=? ORDER BY stamp,memory LIMIT 1 OFFSET ?",
                (action, number - 1),
            ).fetchone()
        return (row[0], 0) if row else None

    def outcome_matches(self, action, which, succeeded):
        self._load_events(action)
        count = self._outcomes.count(action, succeeded, 0, self.indexed - 1)
        if not count:
            return []
        ranks = (count,) if which == "last" else range(1, min(2, count) + 1)
        return [self._outcomes.occurrence(action, n, succeeded) for n in ranks]

    def matches(self, terms, which):
        action = " ".join(terms).casefold()
        if action not in self.actions:
            self._load_events(None)
            return super().matches(terms, which)
        last = which == "last"
        rows = self.game.tape.find(
            action, after_id=None if last else 0, limit=1 if last else 2
        )
        return [(row["time_ms"], 0) for row in rows]
