"""Durable append-only campaign with a bounded tail and indexed hardware blocks."""

import json
import sqlite3
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

from .campaign import checked_row, dump
from .event_index import EventIndex
from .recall import Reader, words
from .snapshot_index import SnapshotIndex
from .spatial import SpatialBlock, SpatialEncoder
from .transitions import TransitionLog


def _collect_paths(paths, obj, prefix):
    """Collect the leaf names used by recall.fields without creating value pairs."""
    if isinstance(obj, dict) and obj:
        for key, value in obj.items():
            name = prefix + "." + key
            if isinstance(value, dict) and value:
                _collect_paths(paths, value, name)
            else:
                paths.add(name)
    else:
        paths.add(prefix)


def _digest(start, data):
    return sha256(start.to_bytes(8, "little") + data).digest()


def _checked(start, data, digest):
    if _digest(start, data) != digest:
        raise ValueError("Campaign journal integrity check failed")
    return data


# Preserve the first two distinct event positions and the latest. A second
# match also proves that a request for a unique occurrence is ambiguous.
_INDEX_ACTION = """
INSERT INTO actions(name,first_turn,first_pos,last_turn,last_pos) VALUES(?,?,?,?,?)
ON CONFLICT(name) DO UPDATE SET
    second_turn=coalesce(actions.second_turn,excluded.last_turn),
    second_pos=coalesce(actions.second_pos,excluded.last_pos),
    last_turn=excluded.last_turn, last_pos=excluded.last_pos
"""


_INDEX_OUTCOME = _INDEX_ACTION.replace("actions", "outcomes")


def _outcome_key(action, succeeded):
    # Separate unknown outcomes, including imported events with no status.
    return ("1" if succeeded is True else "0" if succeeded is False else "?") + action


class Journal:
    """One game owner. SQLite commits each action before it is acknowledged."""

    _application = 0
    _new_page_size = None

    def _connect(self, path):
        return sqlite3.connect(path)

    def _initialize(self):
        """Initialize extra tables before committing a new journal."""

    def __init__(
        self, path, *, interval=128, codec="hevc", share_blocks=False, page_size=None
    ):
        if page_size is not None and (
            type(page_size) is not int
            or page_size not in {1 << n for n in range(9, 17)}
        ):
            raise ValueError(
                "SQLite page size must be a power of two from 512 to 65536"
            )
        if type(interval) is not int or not 1 <= interval <= 4096:
            raise ValueError("Invalid journal interval")
        self.interval = interval
        self.encoder = SpatialEncoder(
            codec=codec, layout="page", quality=100, amplitude=4
        )
        self.db = self._connect(path)
        self.cache = None
        self.blocks_read = 0
        self._snapshots = None
        self._shared = OrderedDict()
        self._known_paths = set()
        self.rows = self
        try:
            db = self.db
            # A failed first transaction in WAL mode may leave the empty
            # database header on disk. Allow a retry only without any schema.
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            if pages == 0 or (
                self._application
                and pages == 1
                and not db.execute("PRAGMA application_id").fetchone()[0]
                and not db.execute("PRAGMA user_version").fetchone()[0]
                and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            ):
                initial_size = page_size or self._new_page_size
                if initial_size is not None:
                    db.execute(f"PRAGMA page_size={initial_size}")
                if self._application:
                    db.execute("PRAGMA journal_mode=WAL")
                db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE campaign(size INTEGER NOT NULL);
                INSERT INTO campaign VALUES(0);
                CREATE TABLE blocks(start INTEGER PRIMARY KEY, payload BLOB, digest BLOB);
                CREATE TABLE pending(turn INTEGER PRIMARY KEY, payload BLOB, digest BLOB);
                CREATE TABLE paths(name TEXT PRIMARY KEY) WITHOUT ROWID;
                CREATE TABLE actions(
                    name TEXT PRIMARY KEY, first_turn INTEGER NOT NULL, first_pos INTEGER NOT NULL,
                    second_turn INTEGER, second_pos INTEGER, last_turn INTEGER NOT NULL, last_pos INTEGER NOT NULL
                ) WITHOUT ROWID;
                CREATE TABLE outcomes(
                    name TEXT PRIMARY KEY, first_turn INTEGER NOT NULL, first_pos INTEGER NOT NULL,
                    second_turn INTEGER, second_pos INTEGER, last_turn INTEGER NOT NULL, last_pos INTEGER NOT NULL
                ) WITHOUT ROWID;
                CREATE TABLE ranks(
                    name TEXT, total INTEGER, start INTEGER, count INTEGER,
                    PRIMARY KEY(name,total)
                ) WITHOUT ROWID;
                PRAGMA user_version=4;
                """)
                if share_blocks:
                    db.execute(
                        "CREATE TABLE block_sources(fingerprint BLOB PRIMARY KEY,start INTEGER NOT NULL) WITHOUT ROWID"
                    )
                    db.execute("PRAGMA user_version=5")
                self._initialize()
                db.commit()
            if db.execute("PRAGMA application_id").fetchone()[0] != self._application:
                raise ValueError("Expected a compatible campaign journal")
            if (
                page_size is not None
                and db.execute("PRAGMA page_size").fetchone()[0] != page_size
            ):
                raise ValueError("Journal already uses a different SQLite page size")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 2, 3, 4, 5):
                raise ValueError("Unsupported campaign journal version")
            if share_blocks and version < 5:
                raise ValueError(
                    "Block sharing requires a new journal or an existing version 5 journal"
                )
            self.compact_index = version >= 2
            self.outcome_index = version >= 3
            self.ordinal_index = version >= 4
            self.share_blocks = version >= 5
            self.size = db.execute("SELECT size FROM campaign").fetchone()[0]
            self.tail = []
            first = self.size - db.execute("SELECT count(*) FROM pending").fetchone()[0]
            for i, data, digest in db.execute("SELECT * FROM pending ORDER BY turn"):
                if i != first + len(self.tail):
                    raise ValueError("Invalid pending turn")
                self.tail.append(json.loads(_checked(i, data, digest)))
        except BaseException:
            self.close()
            raise

    def __len__(self):
        return self.size

    def __getitem__(self, turn):
        return self.recall(turn)

    def warm_snapshots(self):
        """Load sealed history once. Pending values stay in the existing tail."""
        return self._load_snapshots(None)

    def _serial_blocks(self, turn):
        while turn < self.size - len(self.tail):
            start, block = self._change_block(turn)
            yield start, block
            turn = start + len(block.logs)

    def _page_groups(self, turn):
        # Fetch payloads on the SQLite owner thread. Limit temporary input
        # even for blocks with very large metadata.
        group = []
        size = 0
        for start, data, digest in self.db.execute(
            "SELECT start,payload,digest FROM blocks WHERE start>=? ORDER BY start",
            (turn,),
        ):
            if group and (len(group) == 16 or size + len(data) > 1 << 20):
                yield group
                group = []
                size = 0
            group.append((start, _checked(start, data, digest)))
            size += len(data)
        if group:
            yield group

    def _snapshot_blocks(self, turn):
        if self.share_blocks or self.size - len(self.tail) - turn < self.interval * 2:
            yield from self._serial_blocks(turn)
            return
        groups = self._page_groups(turn)
        current = next(groups, None)
        if not current:
            raise ValueError("Missing campaign blocks")
        # Decode the next group while expanding the preceding JSON columns.
        with ThreadPoolExecutor(max_workers=1) as pool:

            def submit(group):
                videos = {}
                for start, data in group:
                    video = SpatialBlock.page_video(data)
                    if video is not None:
                        videos[start] = video
                if videos:
                    return videos, pool.submit(
                        SpatialBlock.decode_pages, tuple(videos.values())
                    )
                return None

            job = submit(current)
            while current:
                pages = {}
                if job is not None:
                    videos, future = job
                    frames = future.result()
                    pages = {key: frames[i : i + 1] for i, key in enumerate(videos)}
                following = next(groups, None)
                if following:
                    job = submit(following)
                for start, data in current:
                    block = SpatialBlock(data, _page=pages.get(start))
                    self.cache = start, block
                    self.blocks_read += 1
                    yield self.cache
                current = following

    def _load_snapshots(self, on_block):
        if self._snapshots is None:
            self._snapshots = SnapshotIndex()
        index = self._snapshots
        strings = {}
        try:
            for start, block in self._snapshot_blocks(index.length):
                if start != index.length or not len(block.logs):
                    raise ValueError("Noncontiguous snapshot index")
                index.append(block, strings)
                if on_block is not None:
                    on_block(start, block.logs)
            if index.length != self.size - len(self.tail):
                raise ValueError("Incomplete snapshot index")
        except BaseException:
            self.clear_snapshots()
            raise
        return index

    def clear_snapshots(self):
        self._snapshots = None

    def recall(self, turn):
        if type(turn) is not int or not 0 <= turn < self.size:
            raise IndexError(turn)
        first = self.size - len(self.tail)
        if turn >= first:
            return json.loads(dump(self.tail[turn - first]))
        if self._snapshots is not None:
            if turn >= self._snapshots.length:
                self.warm_snapshots()
            return self._snapshots.recall(turn)
        start, block = self._change_block(turn)
        return block.recall(turn - start)

    def _change_block(self, turn):
        if turn >= self.size - len(self.tail):
            return None
        if self.cache is None or not self.cache[0] <= turn < self.cache[0] + len(
            self.cache[1].logs
        ):
            row = self.db.execute(
                "SELECT * FROM blocks WHERE start<=? ORDER BY start DESC LIMIT 1",
                (turn,),
            ).fetchone()
            if not row:
                raise ValueError("Missing campaign block")
            start, data, digest = row
            if type(data) is int and self.share_blocks:
                data = self._source(data, start)
                block = self._shared_block(_checked(start, data, digest))
            else:
                block = SpatialBlock(_checked(start, data, digest))
                self.blocks_read += 1
            self.cache = start, block
        start, block = self.cache
        if turn - start >= len(block.logs):
            raise ValueError("Incomplete campaign block")
        return start, block

    def _source(self, source, start):
        if not 0 <= source < start:
            raise ValueError("Invalid campaign block reference")
        row = self.db.execute(
            "SELECT payload,digest FROM blocks WHERE start=?", (source,)
        ).fetchone()
        if not row or not isinstance(row[0], bytes):
            raise ValueError("Missing campaign block source")
        return _checked(source, *row)

    def _shared_block(self, data):
        # Only repeated blocks enter this small cache. Check the actual bytes
        # on every reference, including hits, before using the decoded object.
        key = sha256(data).digest()
        cached = self._shared.get(key)
        if cached is not None:
            self._shared.move_to_end(key)
            return cached
        block = SpatialBlock(data)
        self.blocks_read += 1
        if len(data) <= 65536 and len(block.logs) <= 256:
            self._shared[key] = block
            if len(self._shared) > 8:
                self._shared.popitem(last=False)
        return block

    def _lock(self):
        self.db.execute("BEGIN IMMEDIATE")
        if self.db.execute("SELECT size FROM campaign").fetchone()[0] != self.size:
            raise RuntimeError("Campaign changed. Reopen the journal")
        if self.db.execute("SELECT count(*) FROM pending").fetchone()[0] != len(
            self.tail
        ):
            raise RuntimeError("Campaign sealed. Reopen the journal")

    def _seal(self, rows):
        start = self.size - len(self.tail)
        source = None
        if self.share_blocks:
            # Include the codec so switching a journal writer respects the
            # selected storage backend. Preserve JSON scalar types and order.
            fingerprint = sha256(
                self.encoder.codec.encode() + dump(rows).encode()
            ).digest()
            source = self.db.execute(
                "SELECT start FROM block_sources WHERE fingerprint=?", (fingerprint,)
            ).fetchone()
        if source is None:
            data = self.encoder.encode(rows)
            SpatialBlock(data).verify(rows)
            payload = data
            if self.share_blocks:
                self.db.execute(
                    "INSERT INTO block_sources VALUES(?,?)", (fingerprint, start)
                )
        else:
            payload = source[0]
            data = self._source(payload, start)
            self._shared_block(data).verify(rows)
        self.db.execute(
            "INSERT INTO blocks VALUES(?,?,?)", (start, payload, _digest(start, data))
        )
        if self.ordinal_index:
            counts = Counter()
            for _, events in rows:
                for event in events:
                    if isinstance(event, dict) and isinstance(event.get("action"), str):
                        action = event["action"]
                        counts["*" + action] += 1
                        if type(event.get("succeeded")) is bool:
                            counts[_outcome_key(action, event["succeeded"])] += 1
            self.db.executemany(
                """INSERT INTO ranks(name,total,start,count)
                VALUES(?,coalesce((SELECT max(total) FROM ranks WHERE name=?),0)+?,?,?)""",
                ((name, name, n, start, n) for name, n in counts.items()),
            )
        self.db.execute("DELETE FROM pending")

    def flush(self):
        if self.tail:
            with self.db:
                self._lock()
                self._seal(self.tail)
            self.tail = []

    def _index_rows(self, rows):
        paths = set()
        for turn, row in enumerate(rows, self.size):
            _collect_paths(paths, row[0], "state")
            for pos, event in enumerate(row[1]):
                _collect_paths(paths, event, "event")
                if isinstance(event, dict) and isinstance(event.get("action"), str):
                    if self.outcome_index:
                        key = _outcome_key(event["action"], event.get("succeeded"))
                        self.db.execute(_INDEX_OUTCOME, (key, turn, pos, turn, pos))
                    if self.compact_index:
                        self.db.execute(
                            _INDEX_ACTION,
                            (event["action"], turn, pos, turn, pos),
                        )
                    else:
                        self.db.execute(
                            "INSERT INTO actions VALUES(?,?,?)",
                            (event["action"], turn, pos),
                        )
        paths.difference_update(self._known_paths)
        if paths:
            self.db.executemany(
                "INSERT OR IGNORE INTO paths VALUES(?)", ((k,) for k in paths)
            )
        return paths

    def _remember_paths(self, paths):
        # Add only after commit. Dynamic schemas still work past this cache limit.
        if paths and len(self._known_paths) + len(paths) <= 4096:
            self._known_paths.update(paths)

    def _stage(self, row, seal, serialized):
        """Durably store one turn inside the writer's current transaction."""
        if seal:
            self._seal([*self.tail, row])
        else:
            data = serialized.encode()
            self.db.execute(
                "INSERT INTO pending VALUES(?,?,?)",
                (self.size, data, _digest(self.size, data)),
            )

    def record(self, state, events):
        row, serialized = checked_row(state, events)
        if len(self.tail) >= self.interval:
            self.flush()
        seal = len(self.tail) + 1 == self.interval
        with self.db:
            self._lock()
            paths = self._index_rows([row])
            self._stage(row, seal, serialized)
            self.db.execute("UPDATE campaign SET size=size+1")
        self._remember_paths(paths)
        self.size += 1
        if seal:
            self.tail = []
        else:
            self.tail.append(row)

    def close(self):
        self.encoder.close()
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, kind, *args):
        try:
            if kind is None:
                self.flush()
        finally:
            self.close()


class JournalReader(Reader):
    _events = None
    _events_through = 0

    def warm_events(self):
        """Index only the recorded commands and outcomes, including pending turns."""
        if self._events is None:
            self._events = EventIndex()
        game = self.game
        try:
            while self._events_through < len(game):
                turn = self._events_through
                sealed = len(game) - len(game.tail)
                if turn >= sealed:
                    start = sealed
                    logs = [events for _, events in game.tail]
                else:
                    start, block = game._change_block(turn)
                    logs = block.logs
                self._index_logs(start, logs)
        except BaseException:
            # Discard partial offsets so a failed read can never duplicate hits.
            self.clear_events()
            raise
        return self._events

    def _index_logs(self, start, logs):
        turn = self._events_through
        if turn < start or turn >= start + len(logs):
            return
        if isinstance(logs, TransitionLog):
            events = logs.iter_actions(turn - start)
        else:
            events = (
                (i, pos, e.get("action"), e.get("succeeded"))
                for i in range(turn - start, len(logs))
                for pos, e in enumerate(logs[i])
                if isinstance(e, dict)
            )
        for i, pos, action, status in events:
            if action in self.actions:
                self._events.add(start + i, pos, action, status)
        self._events_through = start + len(logs)

    def warm_history(self):
        """Build both indexes together, decoding each new sealed block once."""
        if self._events is None:
            self._events = EventIndex()
        try:
            self.game._load_snapshots(self._index_logs)
            self.warm_events()
        except BaseException:
            self.clear_events()
            raise

    def clear_events(self):
        self._events = None
        self._events_through = 0

    def refresh(self):
        if self.indexed != len(self.game):
            self.paths = {k for (k,) in self.game.db.execute("SELECT name FROM paths")}
            self.indexed = len(self.game)
        self._inventory_schema()

    def _count_range(self, action, since, through, succeeded):
        if self._events is not None:
            return self.warm_events().count(action, succeeded, since, through)
        if not self.game.ordinal_index:
            return super()._count_range(action, since, through, succeeded)
        if self._missing_status(action, succeeded):
            return None
        name = "*" + action if succeeded is None else _outcome_key(action, succeeded)
        return self._prefix(name, action, succeeded, through + 1) - self._prefix(
            name, action, succeeded, since
        )

    def _prefix(self, name, action, succeeded, stop):
        """Count events before stop using whole blocks plus one partial block."""
        if not stop:
            return 0
        game = self.game
        sealed = len(game) - len(game.tail)
        if stop >= sealed:
            total = game.db.execute(
                "SELECT coalesce(max(total),0) FROM ranks WHERE name=?", (name,)
            ).fetchone()[0]
            logs = (events for _, events in game.tail[: stop - sealed])
        else:
            # At a block start the preceding cumulative total is exact.
            start = game.db.execute(
                "SELECT max(start) FROM blocks WHERE start<=?", (stop,)
            ).fetchone()[0]
            if start is None:
                raise ValueError("Missing campaign block")
            row = game.db.execute(
                "SELECT total,start,count FROM ranks WHERE name=? AND start<=? ORDER BY total DESC LIMIT 1",
                (name, start),
            ).fetchone()
            if row is None:
                return 0
            total, matched, count = row
            if matched < start:
                return total
            total -= count
            if stop == start:
                return total
            _, block = game._change_block(start)
            if isinstance(block.logs, TransitionLog):
                turns = block.logs.action_turns(action, succeeded)
                if turns is not None:
                    if len(turns) != count:
                        raise ValueError("Count index disagrees with block")
                    return total + int(turns.searchsorted(stop - start))
            logs = (block.logs[i] for i in range(stop - start))
        return total + sum(
            1
            for events in logs
            for event in events
            if isinstance(event, dict)
            and event.get("action") == action
            and (succeeded is None or event.get("succeeded") is succeeded)
        )

    def _missing_status(self, action, succeeded):
        return (
            succeeded is not None
            and self.game.db.execute(
                "SELECT 1 FROM outcomes WHERE name=?", (_outcome_key(action, None),)
            ).fetchone()
            is not None
        )

    def ordinal_match(self, action, number, succeeded):
        if self._events is not None:
            return self.warm_events().occurrence(action, number, succeeded)
        game = self.game
        if not game.ordinal_index:
            return super().ordinal_match(action, number, succeeded)
        if self._missing_status(action, succeeded):
            return None
        name = "*" + action if succeeded is None else _outcome_key(action, succeeded)
        row = game.db.execute(
            "SELECT total,start,count FROM ranks WHERE name=? AND total>=? ORDER BY total LIMIT 1",
            (name, number),
        ).fetchone()
        if row is None:
            total = game.db.execute(
                "SELECT coalesce(max(total),0) FROM ranks WHERE name=?", (name,)
            ).fetchone()[0]
            start = len(game) - len(game.tail)
            logs = (events for _, events in game.tail)
            number -= total
        else:
            total, start, count = row
            block_start, block = game._change_block(start)
            number -= total - count
            if block_start != start or not 1 <= number <= count:
                raise ValueError("Invalid ordinal index")
            logs = block.logs
            if isinstance(logs, TransitionLog):
                turns = logs.action_turns(action, succeeded)
                if turns is not None:
                    if len(turns) != count:
                        raise ValueError("Ordinal index disagrees with block")
                    return start + int(turns[number - 1]), 0
        matches = [
            (turn, pos)
            for turn, events in enumerate(logs, start)
            for pos, event in enumerate(events)
            if isinstance(event, dict)
            and event.get("action") == action
            and (succeeded is None or event.get("succeeded") is succeeded)
        ]
        if row is not None and len(matches) != count:
            raise ValueError("Ordinal index disagrees with block")
        return matches[number - 1] if number <= len(matches) else None

    def outcome_matches(self, action, which, succeeded):
        if not self.game.outcome_index:
            return super().outcome_matches(action, which, succeeded)
        row = self.game.db.execute(
            "SELECT first_turn,first_pos,second_turn,second_pos,last_turn,last_pos FROM outcomes WHERE name=? AND NOT EXISTS (SELECT 1 FROM outcomes WHERE name=?)",
            (_outcome_key(action, succeeded), _outcome_key(action, None)),
        ).fetchone()
        return self._positions(row, which)

    @staticmethod
    def _positions(row, which):
        if row is None:
            return []
        if which == "last":
            return [row[4:]]
        return [row[:2]] if row[2] is None else [row[:2], row[2:4]]

    def matches(self, terms, which):
        action = " ".join(terms).casefold()
        if action in self.actions:
            if self.game.compact_index:
                row = self.game.db.execute(
                    "SELECT first_turn,first_pos,second_turn,second_pos,last_turn,last_pos FROM actions WHERE name=?",
                    (action,),
                ).fetchone()
                return self._positions(row, which)
            if which == "last":
                return self.game.db.execute(
                    "SELECT turn,pos FROM actions WHERE name=? ORDER BY turn DESC,pos DESC LIMIT 1",
                    (action,),
                ).fetchall()
            return self.game.db.execute(
                "SELECT turn,pos FROM actions WHERE name=? ORDER BY turn,pos LIMIT 2",
                (action,),
            ).fetchall()
        required = words(" ".join(terms))
        return [
            (i, j)
            for i, (_, events) in enumerate(self.game)
            for j, event in enumerate(events)
            if required <= words(dump(event))
        ]
