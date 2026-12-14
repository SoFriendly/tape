"""Bounded same-event filters for histories with many custom events."""

import struct
from collections import Counter
from json.encoder import encode_basestring
from zlib import crc32

from .campaign import dump

STANDARD = frozenset(("action", "player", "outcome", "succeeded"))
_MAX_KEYS = 32
_MAX_FIELDS = 8
_MAX_TURNS = 16
_MAGIC = b"ES1"
_PROJECTED = b"ES2"


class _Projected(dict):
    """Keep the vocabulary fixed so omitted values can never exclude a hit."""

    def __init__(self, table, retained=None):
        super().__init__(table)
        self.retained = frozenset().union(*table) if retained is None else retained

    def copy(self):
        return _Projected(self, self.retained)


def _project(table, key, turn):
    # Each key is a set of hashes, so repeated codes identify values shared
    # by different event signatures. Exclude one-offs like per-event IDs.
    counts = Counter(code for signature in (*table, key) for code in signature)
    retained = frozenset(code for code, n in counts.items() if n > 1)
    if not retained:
        return None
    merged = {}
    for signature, hits in (*table.items(), (key, (turn,))):
        reduced = signature & retained
        previous = merged.get(reduced, ())
        if previous is None or hits is None:
            merged[reduced] = None
        else:
            combined = tuple(sorted(set(previous).union(hits)))
            merged[reduced] = combined if len(combined) <= _MAX_TURNS else None
    if len(merged) > _MAX_KEYS:
        return None
    return _Projected(merged, retained)


def _code(path, value):
    # Query equality distinguishes JSON types but considers both floating zeros equal.
    if type(value) is str:
        # Same compact UTF-8 JSON pair as dump, without constructing an
        # encoder for every new string (e.g. unique observation references).
        return crc32(f"[{encode_basestring(path)},{encode_basestring(value)}]".encode())
    if type(value) is float and value == 0:
        value = 0.0
    return crc32(dump((path, value)).encode())


def _indexed(path):
    return path == "succeeded" or path.partition(".")[0] not in STANDARD


def collect(event, paths, key, lookup, prefix=""):
    """Visit each leaf once, retaining paths even when signatures overflow."""
    for name, value in event.items():
        path = prefix + name
        if isinstance(value, dict) and value:
            collect(value, paths, key, lookup, path + ".")
            continue
        paths.add("event." + path)
        if key is None or len(key) > _MAX_FIELDS or not _indexed(path):
            continue
        if isinstance(value, (dict, list)):
            continue
        cacheable = len(path) <= 128 and (
            not isinstance(value, str) or len(value) <= 128
        )
        key.add(lookup(path, value) if cacheable else _code(path, value))


def add(table, turn, key):
    """Every extra event must be represented, or the whole filter is disabled."""
    if turn >= 65536 or len(key) > _MAX_FIELDS:
        return None
    key = frozenset(key)
    if isinstance(table, _Projected):
        key = key & table.retained
    if key not in table and len(table) >= _MAX_KEYS:
        return None if isinstance(table, _Projected) else _project(table, key, turn)
    previous = table.get(key, ())
    if previous is not None and previous[-1:] != (turn,):
        table[key] = (*previous, turn) if len(previous) < _MAX_TURNS else None
    return table


def candidates(table, where):
    required = {_code(k, v) for k, v in where.items() if _indexed(k)}
    if isinstance(table, _Projected):
        required.intersection_update(table.retained)
        if not required:
            return None
    turns = set()
    for key, hits in table.items():
        if required <= key:
            if hits is None:
                return None
            turns.update(hits)
            if len(turns) > 64:
                return None
    return tuple(sorted(turns))


def encode(table):
    output = bytearray(_PROJECTED if isinstance(table, _Projected) else _MAGIC)
    output.append(len(table))
    for key, hits in table.items():
        offsets = hits or ()
        output.extend(
            struct.pack(
                f"<BB{len(key)}I{len(offsets)}H",
                len(key),
                len(offsets),
                *sorted(key),
                *offsets,
            )
        )
    return bytes(output)


def decode(data, turns):
    if not data.startswith((_MAGIC, _PROJECTED)):
        return None, data
    if len(data) < 4 or not 1 <= data[3] <= _MAX_KEYS:
        raise ValueError("Invalid event signature table")
    pos = 4
    table = {}
    for _ in range(data[3]):
        if pos + 2 > len(data):
            raise ValueError("Truncated event signature")
        n, m = data[pos : pos + 2]
        pos += 2
        end = pos + 4 * n + 2 * m
        if n > _MAX_FIELDS or m > _MAX_TURNS or end > len(data):
            raise ValueError("Invalid event signature lengths")
        values = struct.unpack_from(f"<{n}I{m}H", data, pos)
        key = frozenset(values[:n])
        hits = values[n:]
        if (
            len(key) != n
            or key in table
            or tuple(sorted(set(hits))) != hits
            or (hits and hits[-1] >= turns)
        ):
            raise ValueError("Invalid event signature entries")
        table[key] = hits or None
        pos = end
    if data.startswith(_PROJECTED):
        table = _Projected(table)
    return table, data[pos:]
