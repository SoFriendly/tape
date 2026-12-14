"""Write sparse tick updates directly into indexed TAPE archives."""

import json
from functools import lru_cache

import numpy as np

from .campaign import dump
from .snapshot_index import decode_snapshot
from .spatial import TRANSITION_LAYOUTS, SpatialBlock, SpatialEncoder, _write_indexed
from .transitions import TransitionLog, _pack, pack_timeline


def _token(value):
    if type(value) is str:
        return json.encoder.encode_basestring(value)
    if type(value) is int:
        return str(value)
    token = dump(value)
    if (
        type(value) not in (int, str, float, bool, type(None))
        and json.loads(token) != value
    ):
        raise ValueError("Use JSON values with string keys")
    return token


def _event_tokens(events):
    # Freeze caller-owned mutable data immediately. Keep singleton records in
    # column form when possible, and accept heterogeneous lists and scalar events.
    if len(events) == 1 and isinstance(events[0], dict) and events[0]:
        if not all(isinstance(key, str) for key in events[0]):
            raise ValueError("Event keys must be strings")
        return {k: _token(v) for k, v in events[0].items()}
    return _token(events)


def _event_columns(logs):
    if logs and isinstance(logs[0], dict):
        keys = list(logs[0])
        if all(isinstance(log, dict) and list(log) == keys for log in logs):
            return keys, [[log[k] for log in logs] for k in keys]

    def as_list(log):
        if isinstance(log, str):
            return log
        fields = ",".join(
            json.encoder.encode_basestring(k) + ":" + v for k, v in log.items()
        )
        return "[{" + fields + "}]"

    return None, [[as_list(log) for log in logs]]


class _Changes:
    """A checkpoint followed only by explicit value and event changes."""

    def __init__(self, state):
        self.columns = {key: [token] for key, token in state.items()}
        self.times = {key: [] for key in state}
        self.logs = {}

    def put(self, tick, key, token):
        if not tick:
            if token:
                self.columns[key] = [token]
                self.times[key] = []
            else:
                self.columns.pop(key, None)
                self.times.pop(key, None)
        else:
            if key not in self.columns:
                self.columns[key] = [""]
                self.times[key] = []
            self.columns[key].append(token)
            self.times[key].append(tick)

    def seal(self, n, encoder):
        if len(self.columns) * n > 16_777_216:
            raise ValueError("Too many state slots")
        mask = np.zeros((n, len(self.columns) + 1), bool)
        columns = {}
        for i, (key, values) in enumerate(self.columns.items()):
            mask[self.times[key], i] = True
            columns[key] = _pack(values)
        mask[list(self.logs), -1] = True
        keys, event_columns = _event_columns(list(self.logs.values()))
        events = [keys, [_pack(values) for values in event_columns]]
        metadata, codes, count = pack_timeline(mask, columns, events)
        payload = encoder._encode_block(
            metadata, codes, np.arange((count - 1).bit_length())
        )
        # Check the actual serialized archive, including the off-chip event stream.
        restored = SpatialBlock(payload)
        if list(restored.tables) != list(self.columns):
            raise ValueError("Field order changed")
        if not np.array_equal(
            restored.slots, np.cumsum(mask[:, :-1], axis=0, dtype="<u2")
        ):
            raise ValueError("Change times changed")
        for key, expected in self.columns.items():
            table = restored.tables[key]
            if not table.matches(expected):
                raise ValueError("Changed value failed verification")
        if not np.array_equal(restored.logs.occupied, mask[:, -1]):
            raise ValueError("Event times changed")
        if restored.logs.keys != keys or not all(
            col.matches(expected)
            for col, expected in zip(restored.logs.columns, event_columns, strict=True)
        ):
            raise ValueError("Event log failed verification")
        return n, payload


def _blocks(patches, ticks, interval, encoder):
    state = {}
    block = _Changes(state)
    start = 0
    previous = -1
    for tick, changed, removed, events in patches:
        if type(tick) is not int or not previous < tick < ticks:
            raise ValueError("Patch ticks must increase and fall inside the archive")
        if (
            not isinstance(changed, dict)
            or not isinstance(removed, (list, tuple))
            or not isinstance(events, list)
            or not all(isinstance(k, str) for k in (*changed, *removed))
            or changed.keys() & set(removed)
        ):
            raise ValueError("Invalid patch")
        while tick >= start + interval:
            yield block.seal(interval, encoder)
            start += interval
            block = _Changes(state)
        local = tick - start
        for key in removed:
            if key in state:
                del state[key]
                block.put(local, key, "")
        for key, value in changed.items():
            token = _token(value)
            if state.get(key) != token:
                state[key] = token
                block.put(local, key, token)
        if events:
            block.logs[local] = _event_tokens(events)
        previous = tick
    while start < ticks:
        yield block.seal(min(interval, ticks - start), encoder)
        start += interval
        block = _Changes(state)


class DeltaWriter(SpatialEncoder):
    """Reuse one hardware session across files. Use as a context manager."""

    def __init__(self, codec="hevc", layout="reel", quality=100, amplitude=4):
        if layout not in TRANSITION_LAYOUTS:
            raise ValueError("Expected a transition layout")
        super().__init__(codec, layout, quality, amplitude)

    def write(self, path, patches, *, ticks, interval=4096):
        """Write (tick, changed, removed, events) patches. Omitted ticks hold state."""
        if (
            type(ticks) is not int
            or ticks < 1
            or type(interval) is not int
            or not 1 <= interval <= 4096
        ):
            raise ValueError("Invalid tick count or block interval")
        _write_indexed(path, _blocks(patches, ticks, interval, self), interval)


def _block_updates(block, lo, hi, selected, events):
    """Compare local codes only inside a block. The first row is a checkpoint."""
    columns = [
        (j, key, table)
        for j, (key, table) in enumerate(block.tables.items())
        if selected is None or key in selected
    ]
    slots = block.slots
    touched = np.zeros(hi - lo, dtype=bool)
    touched[0] = True
    for j, _, _ in columns:
        touched[1:] |= slots[lo + 1 : hi, j] != slots[lo : hi - 1, j]
    lazy_log = isinstance(block.logs, TransitionLog)
    if events:
        if lazy_log:
            touched |= block.logs.occupied[lo:hi]
        else:
            touched |= [bool(log) for log in block.logs[lo:hi]]
    for idx in np.flatnonzero(touched):
        i = lo + int(idx)
        tokens = {
            key: table[slots[i, j]]
            for j, key, table in columns
            if i == lo or slots[i, j] != slots[i - 1, j]
        }
        log = block.logs[i] if events else []
        # TransitionLog reconstructs fresh objects. The other layouts keep
        # mutable event lists in the block cache.
        if log and not lazy_log:
            log = json.loads(dump(log))
        yield i, tokens, log


def changes(history, after=-1, through=None, *, fields=None, include_events=True):
    """Yield DeltaWriter patches in (after, through], with absolute turn numbers.

    Start at -1 to include initial state. Fields restrict top-level state keys.
    Event lists are independent of the field filter. Omitted turns hold state.
    """
    size = len(getattr(history, "rows", history))
    if through is None:
        through = size - 1
    if (
        type(after) is not int
        or type(through) is not int
        or not -1 <= after <= through < size
    ):
        raise ValueError("Expected -1 <= after <= through < history length")
    if isinstance(fields, str):
        raise TypeError("Expected a collection of field names")
    selected = None if fields is None else set(fields)
    if selected is not None and not all(isinstance(k, str) for k in selected):
        raise TypeError("Expected string field names")
    if after == through:
        return
    load = getattr(history, "_change_block", None)
    previous = {}
    cursor = max(0, after)
    while cursor <= through:
        loaded = load(cursor) if load else None
        if loaded is None:
            state, log = history.recall(cursor)
            first = cursor
            tokens = {
                k: dump(v)
                for k, v in state.items()
                if selected is None or k in selected
            }
            rows = [(0, tokens, log if include_events else [])]
            stop = cursor + 1
        else:
            first, block = loaded
            stop = min(through + 1, first + len(block.logs))
            rows = _block_updates(
                block, cursor - first, stop - first, selected, include_events
            )
        for local, tokens, log in rows:
            tick = first + local
            # A key may vanish from an entire block, including its dictionary.
            if tick == cursor:
                for key in previous.keys() - tokens.keys():
                    tokens[key] = ""
            changed = {}
            removed = []
            for key, token in tokens.items():
                if previous.get(key, "") == token:
                    continue
                if token:
                    previous[key] = token
                    if tick > after:
                        changed[key] = json.loads(token)
                else:
                    previous.pop(key)
                    removed.append(key)
            if tick > after and (changed or removed or log):
                yield tick, changed, sorted(removed), log if log else []
        cursor = stop


_canonical = json.JSONEncoder(
    sort_keys=True, ensure_ascii=False, allow_nan=False
).encode


def _project(value, keys):
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            return ""
        value = value[key]
    # Object member order does not affect a field. Retain JSON scalar types.
    return _canonical(value)


def _field_runs(block, lo, hi, root, project):
    """Visit changed dictionary codes, including a missing root column."""
    if root not in block.tables:
        yield lo, ""
        return
    j = list(block.tables).index(root)
    codes = block.slots[lo:hi, j]
    table = block.tables[root]

    def token(code):
        raw = table[code]
        return project(raw) if raw else ""

    yield lo, token(codes[0])
    for offset in np.flatnonzero(codes[1:] != codes[:-1]):
        i = int(offset) + 1
        yield lo + i, token(codes[i])


def _evidence(turn, previous, current, events):
    return {
        "turn": turn,
        "before": {"value": decode_snapshot(previous)} if previous else {},
        "after": {"value": decode_snapshot(current)} if current else {},
        "events": events,
    }


def field_changes(history, keys, after=-1, through=None):
    """Yield changes to a single path in (after, through] with original events.

    Keys are literal object names. A missing field is {} and a present field
    is {"value": ...}, including JSON null. Lists are returned as whole values.
    """
    if (
        not isinstance(keys, (list, tuple))
        or not keys
        or not all(isinstance(key, str) for key in keys)
    ):
        raise TypeError("Expected a nonempty list or tuple of string keys")
    keys = tuple(keys)
    size = len(getattr(history, "rows", history))
    if through is None:
        through = size - 1
    if (
        type(after) is not int
        or type(through) is not int
        or not -1 <= after <= through < size
    ):
        raise ValueError("Expected -1 <= after <= through < history length")
    if after == through:
        return
    previous = ""
    cursor = max(0, after)
    index = getattr(history, "_snapshots", None)
    if index is not None and cursor < history.size - len(history.tail):
        stop = min(through + 1, history.size - len(history.tail))
        if index.length < stop:
            index = history.warm_snapshots()

        @lru_cache(maxsize=256)
        def project_state(fragment):
            return _project(decode_snapshot(fragment[1:-1]), keys)

        for turn, current, raw in index.field_runs(cursor, stop, project_state):
            if turn > after and current != previous:
                yield _evidence(turn, previous, current, decode_snapshot(raw))
            previous = current
        cursor = stop

    # After consulting the snapshot index only pending turns can remain.
    if cursor > through:
        return
    load = getattr(history, "_change_block", None) if index is None else None

    @lru_cache(maxsize=256)
    def project_column(raw):
        return _project(decode_snapshot(raw), keys[1:])

    while cursor <= through:
        loaded = load(cursor) if load else None
        if loaded is None:
            state, events = history.recall(cursor)
            start = cursor
            stop = cursor + 1
            runs = [(0, _project(state, keys))]
            logs = [events]
        else:
            start, block = loaded
            logs = block.logs
            stop = min(through + 1, start + len(logs))
            runs = _field_runs(
                block, cursor - start, stop - start, keys[0], project_column
            )
        for i, current in runs:
            if current != previous and start + i > after:
                events = logs[i]
                if not isinstance(logs, TransitionLog):
                    events = json.loads(dump(events))
                yield _evidence(start + i, previous, current, events)
            previous = current
        cursor = stop
