"""Size-first immutable GitHub snapshot. Decode the full XZ stream on open."""

import json
import lzma
from collections import Counter
from hashlib import sha256

from .event_pages import dump
from .github_compact import DENSE, MAX_FILE, MAX_RAW, MAX_ROWS

# Preserve field order and represent only exact, present string copies.
COPIES = {"sha": "ref", "updated": "created"}


def _signature(rows):
    digest = sha256()
    total = 0
    for row in rows:
        raw = dump(row).encode()
        total += len(raw) + 1
        if total > MAX_RAW:
            raise ValueError("Expanded snapshot too large")
        digest.update(raw)
        digest.update(b"\n")
    return digest.digest()


def _columns(rows):
    groups = {}
    order = []
    for row in rows:
        aliases = tuple(
            k
            for k, v in COPIES.items()
            if isinstance(row.get(k), str) and row[k] == row.get(v)
        )
        schema = (tuple(row), aliases)
        if schema not in groups:
            groups[schema] = (len(groups), {k: [] for k in row if k not in aliases})
        index, columns = groups[schema]
        order.append(index)
        for key, values in columns.items():
            values.append(row[key])
    return [
        order,
        [
            [keys, aliases, list(columns.values())]
            for (keys, aliases), (_, columns) in groups.items()
        ],
    ]


def _restore(payload):
    order, tables = payload
    if (
        not isinstance(order, list)
        or not 0 < len(order) <= MAX_ROWS
        or not isinstance(tables, list)
        or any(type(i) is not int or not 0 <= i < len(tables) for i in order)
    ):
        raise ValueError("Invalid row order")
    counts = Counter(order)
    if len(counts) != len(tables):
        raise ValueError("Unused schema")
    groups = []
    for i, (keys, aliases, columns) in enumerate(tables):
        if (
            not isinstance(keys, list)
            or not all(isinstance(k, str) for k in keys)
            or len(set(keys)) != len(keys)
            or not isinstance(aliases, list)
            or not isinstance(columns, list)
        ):
            raise ValueError("Invalid column schema")
        if any(
            k not in COPIES or k not in keys or COPIES[k] not in keys for k in aliases
        ):
            raise ValueError("Invalid copied field")
        values = dict(zip((k for k in keys if k not in aliases), columns, strict=True))
        if not values or any(
            not isinstance(v, list) or len(v) != counts[i] for v in values.values()
        ):
            raise ValueError("Invalid column length")
        for key in aliases:
            values[key] = values[COPIES[key]]
        groups.append((keys, values))
    positions = [0] * len(groups)
    for i in order:
        keys, values = groups[i]
        yield {k: values[k][positions[i]] for k in keys}
        positions[i] += 1


def write_new(path, rows):
    if not 0 < len(rows) <= MAX_ROWS:
        raise ValueError("Unsupported snapshot count")
    digest = _signature(rows)
    raw = dump(_columns(rows)).encode()
    if len(raw) > MAX_RAW:
        raise ValueError("Column payload too large")
    packed = lzma.compress(
        raw,
        filters=[{"id": lzma.FILTER_LZMA2, "preset": 6, "pb": 0, "dict_size": 1 << 25}],
    )
    if len(packed) + len(DENSE) + 32 > MAX_FILE:
        raise ValueError("Archive too large")
    with path.open("xb") as f:
        f.write(DENSE + digest)
        f.write(packed)


def decode(data):
    if not data.startswith(DENSE) or len(data) > MAX_FILE:
        raise ValueError("Invalid dense snapshot")
    start = len(DENSE) + 32
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=64 << 20)
    try:
        raw = decoder.decompress(memoryview(data)[start:], max_length=MAX_RAW + 1)
        if len(raw) > MAX_RAW or not decoder.eof or decoder.unused_data:
            raise ValueError("Invalid dense stream")
        rows = list(_restore(json.loads(raw)))
        if _signature(rows) != data[len(DENSE) : start]:
            raise ValueError("Dense record digest mismatch")
        return rows
    except (lzma.LZMAError, TypeError, KeyError, RecursionError) as exc:
        raise ValueError("Corrupt dense snapshot") from exc
