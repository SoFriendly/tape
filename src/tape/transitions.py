"""Factor event text and changing values out of the shared timeline."""

import json
import re
from functools import lru_cache
from struct import pack, unpack_from

import numpy as np

from .campaign import dump

# JSON escapes literal NUL, so this separator cannot occur in a serialized value.
_DIGITS = re.compile(r"(?<![0-9])[0-9]{1,15}(?![0-9])")


def _metadata(columns, events, patterns):
    """Keep integer streams out of the JSON parser on a cache miss."""
    body = bytearray()

    def vector(values):
        lo, hi = min(values), max(values)
        if lo >= 0 and hi <= 255:
            dtype = "u1"
        elif -128 <= lo <= hi <= 127:
            dtype = "i1"
        elif -32768 <= lo <= hi <= 32767:
            dtype = "<i2"
        else:
            dtype = "<i8"
        entry = [len(body), len(values), dtype]
        body.extend(np.asarray(values, dtype=dtype).tobytes())
        return entry

    for spec in (*columns.values(), *events[1]):
        if spec[0] in ("template", "dict"):
            spec[2] = vector(spec[2])
        if spec[0] == "template":
            spec[3] = [[vector(d), vector(w)] for d, w in spec[3]]
    header = dump([columns, events, patterns]).encode()
    return pack("<I", len(header)) + header + body


def read_metadata(raw):
    size = unpack_from("<I", raw)[0]
    end = 4 + size
    if end > len(raw):
        raise ValueError("Invalid transition header")
    columns, events, patterns = json.loads(raw[4:end])

    def vector(entry):
        offset, n, dtype = entry
        if (
            dtype not in ("u1", "i1", "<i2", "<i8")
            or not 1 <= n <= 4096
            or not 0 <= offset < len(raw) - end
        ):
            raise ValueError("Invalid numeric column")
        return np.frombuffer(raw, dtype=dtype, count=n, offset=end + offset)

    for spec in (*columns.values(), *events[1]):
        if spec[0] in ("dict", "template"):
            spec[2] = vector(spec[2])
        if spec[0] == "template":
            spec[3] = [[vector(d), vector(w)] for d, w in spec[3]]
    return columns, events, patterns


def _pack(values):
    """Choose a reversible representation for a sequence of JSON strings."""
    if len(values) < 8:
        return ["raw", values]
    if all(re.fullmatch(r"-?[0-9]{1,18}", v) for v in values):
        nums = np.array(values, dtype=np.int64)
        diff = np.diff(nums)
        if np.all(diff == diff[0]):
            return ["step", len(values), int(nums[0]), int(diff[0])]
    unique = dict.fromkeys(values)
    if len(unique) <= len(values) // 2:
        codes = {v: i for i, v in enumerate(unique)}
        return ["dict", list(unique), [codes[v] for v in values]]
    if len(values[0]) <= 1024 and all(len(v) == len(values[0]) for v in values):
        return ["fixed", ["".join(col) for col in zip(*values, strict=True)]]
    # Variable-width counters in otherwise repeated log messages. Columns
    # correspond to digit positions in the text, not to game-specific names.
    templates = {}
    ids = []
    numbers = []
    for value in values:
        parts = _DIGITS.split(value)
        template = "\x00".join(parts)
        ids.append(templates.setdefault(template, len(templates)))
        if len(templates) > len(values) // 2 or len(parts) > 65:
            return ["raw", values]
        for j, match in enumerate(_DIGITS.finditer(value)):
            if j == len(numbers):
                numbers.append(([], []))
            text = match.group()
            nums, widths = numbers[j]
            nums.append(int(text))
            widths.append(len(text))
    columns = []
    for nums, widths in numbers:
        columns.append([np.diff(nums, prepend=0).tolist(), widths])
    return ["template", list(templates), ids, columns]


class _Values:
    def __init__(self, spec):
        self.kind = spec[0]
        self.data = spec[1:]
        if self.kind == "template":
            templates, ids, columns = self.data
            self.parts = [s.split("\x00") for s in templates]
            self.numbers = []
            counts = np.array([len(row) - 1 for row in self.parts])[ids]
            for j, (diff, widths) in enumerate(columns):
                indexes = np.cumsum(counts > j) - 1
                if (
                    indexes[-1] + 1 != len(diff)
                    or len(widths) != len(diff)
                    or np.min(widths) < 1
                    or np.max(widths) > 15
                ):
                    raise ValueError("Invalid numeric stream")
                self.numbers.append((indexes, np.cumsum(diff, dtype=np.int64), widths))

    def __len__(self):
        if self.kind == "step":
            return self.data[0]
        if self.kind == "fixed":
            return len(self.data[0][0])
        if self.kind in ("template", "dict"):
            return len(self.data[1])
        if self.kind == "raw":
            return len(self.data[0])
        raise ValueError("Unknown column type")

    def equal_token(self, token):
        """Compare serialized values without reconstructing unrelated fields."""
        if self.kind == "dict":
            values, ids = self.data
            if token not in values:
                return np.zeros(len(ids), dtype=bool)
            return np.asarray(ids) == values.index(token)
        return np.fromiter(
            (self[i] == token for i in range(len(self))), dtype=bool, count=len(self)
        )

    def matches(self, expected):
        if len(self) != len(expected):
            return False
        if self.kind == "raw":
            return self.data[0] == expected
        if self.kind == "fixed":
            return all(
                "".join(chars) == stored
                for chars, stored in zip(
                    zip(*expected, strict=True), self.data[0], strict=True
                )
            )
        if self.kind == "dict":
            values, ids = self.data
            return all(
                values[idx] == token for idx, token in zip(ids, expected, strict=True)
            )
        return all(self[i] == v for i, v in enumerate(expected))

    def __getitem__(self, i):
        i = int(i)
        if self.kind == "raw":
            return self.data[0][i]
        if self.kind == "dict":
            return self.data[0][self.data[1][i]]
        if self.kind == "step":
            return str(self.data[1] + i * self.data[2])
        if self.kind == "fixed":
            return "".join(col[i] for col in self.data[0])
        if self.kind != "template":
            raise ValueError("Unknown column type")
        parts = self.parts[self.data[1][i]]
        result = [parts[0]]
        for j, part in enumerate(parts[1:]):
            indexes, nums, widths = self.numbers[j]
            k = indexes[i]
            result.extend([str(nums[k]).zfill(widths[k]), part])
        return "".join(result)


def _events(logs):
    if logs and len(logs[0]) == 1 and isinstance(logs[0][0], dict):
        keys = list(logs[0][0])
        if keys and all(
            len(log) == 1 and isinstance(log[0], dict) and list(log[0]) == keys
            for log in logs
        ):
            return [keys, [_pack([dump(log[0][key]) for log in logs]) for key in keys]]
    return [None, [_pack([dump(log) for log in logs])]]


def encode_transitions(rows, tables, slots):
    """One code per tick identifies the changed properties and presence of events."""
    mask = np.zeros((len(rows), len(tables) + 1), bool)
    mask[1:, :-1] = slots[1:] != slots[:-1]
    mask[:, -1] = [bool(log) for _, log in rows]
    columns = {}
    for j, (key, values) in enumerate(tables.items()):
        tokens = [values[0], *(values[c] for c in slots[mask[:, j], j])]
        columns[key] = _pack(tokens)
    events = _events([log for _, log in rows if log])
    return pack_timeline(mask, columns, events)


def pack_timeline(mask, columns, events):
    packed = np.packbits(mask, axis=1)
    keys = packed.view(f"V{packed.shape[1]}").reshape(-1)
    _, first, ids, counts = np.unique(
        keys, return_index=True, return_inverse=True, return_counts=True
    )
    order = np.argsort(-counts, kind="stable")
    patterns = [np.flatnonzero(mask[first[i]]).tolist() for i in order]
    codes = np.argsort(order)[ids].astype("<u2").reshape(-1, 1)
    return _metadata(columns, events, patterns), codes, len(patterns)


class TransitionLog:
    """Keep occurrence positions and format only the event list being read."""

    def __init__(self, spec, occupied):
        self.keys, values = spec
        self.columns = [_Values(col) for col in values]
        self.positions = np.cumsum(occupied, dtype=np.int32) - 1
        self.occupied = occupied.copy()
        if any(len(col) != self.positions[-1] + 1 for col in self.columns):
            raise ValueError("Invalid event count")

    def __len__(self):
        return len(self.positions)

    def iter_actions(self, first=0):
        """Yield tick, position, command and status, skipping unrelated columns."""
        if self.keys is None:
            for i in range(first, len(self)):
                for pos, event in enumerate(self[i]):
                    if isinstance(event, dict):
                        yield i, pos, event.get("action"), event.get("succeeded")
            return
        if "action" not in self.keys:
            return
        # Typical action and outcome columns repeat a small vocabulary.
        # Keep the cache local to this block and never retain player text.
        parse = lru_cache(maxsize=64)(json.loads)
        actions = self.columns[self.keys.index("action")]
        statuses = (
            self.columns[self.keys.index("succeeded")]
            if "succeeded" in self.keys
            else None
        )
        for i in range(first, len(self)):
            if self.occupied[i]:
                pos = self.positions[i]
                yield (
                    i,
                    0,
                    parse(actions[pos]),
                    parse(statuses[pos]) if statuses is not None else None,
                )

    def action_turns(self, action, succeeded):
        """For single-event columns, map matching event positions back to ticks."""
        if self.keys is None:
            return None
        if "action" not in self.keys or (
            succeeded is not None and "succeeded" not in self.keys
        ):
            return np.empty(0, dtype=np.intp)
        match = self.columns[self.keys.index("action")].equal_token(dump(action))
        if succeeded is not None:
            match &= self.columns[self.keys.index("succeeded")].equal_token(
                dump(succeeded)
            )
        return np.flatnonzero(self.occupied)[match]

    def __getitem__(self, t):
        if not self.occupied[t]:
            return []
        pos = self.positions[t]
        if self.keys is None:
            return json.loads(self.columns[0][pos])
        return [
            {
                key: json.loads(col[pos])
                for key, col in zip(self.keys, self.columns, strict=True)
            }
        ]


def expand_transitions(spec, codes):
    columns, events, patterns = spec
    if len(columns) * len(codes) > 16_777_216:
        raise ValueError("Too many fields")
    masks = np.zeros((len(patterns), len(columns) + 1), bool)
    for i, indices in enumerate(patterns):
        masks[i, indices] = True
    changes = masks[codes[:, 0]]
    if changes[0, :-1].any():
        raise ValueError("Missing initial snapshot")
    slots = np.cumsum(changes[:, :-1], axis=0, dtype="<u2")
    tables = {k: _Values(v) for k, v in columns.items()}
    if any(
        len(table) != int(last) + 1
        for table, last in zip(tables.values(), slots[-1], strict=True)
    ):
        raise ValueError("Invalid transition count")
    return tables, TransitionLog(events, changes[:, -1]), slots
