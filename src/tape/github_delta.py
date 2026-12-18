"""Local transfer deltas for immutable GitHub v4 snapshots."""

import json
import os
import re
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import zstandard as zstd

from .event_pages import dump
from .github_compact import MAX_FILE, MAX_RAW, MAX_ROWS
from .github_dense import decode, write_new

MAGIC = b"TAPEGHD1"


def _read(path):
    with path.open("rb") as f:
        raw = f.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        raise ValueError("Oversized artifact")
    return raw


def _key(row):
    return sha256(dump({**row, "snapshot": None}).encode()).digest()


def _identity(row):
    return row["project"], row["kind"], row["ref"]


def _edit(before, index, row, stamp, index_map):
    """Copy existing fields, including the original body, when the shape permits."""
    previous = before[index]
    changes = {
        k: v
        for k, v in row.items()
        if k != "snapshot" and (k not in previous or dump(previous[k]) != dump(v))
    }
    candidate = previous | {"snapshot": stamp} | changes
    if list(candidate) == list(row):
        return ["edit", index, changes]
    # An older GitHub export may have no parents field. Preserve insertion order.
    if "parents" not in previous and "parents" in changes and row["kind"] == "commit":
        keys = list(candidate)
        keys.remove("parents")
        pos = list(row).index("parents")
        keys.insert(pos, "parents")
        if (
            keys == list(row)
            and isinstance(row["parents"], list)
            and all(isinstance(v, str) for v in row["parents"])
        ):
            changes["parents"] = [
                before_index - index
                if (before_index := index_map.get((row["project"], "commit", sha)))
                is not None
                else sha
                for sha in row["parents"]
            ]
            return ["parents", index, changes, pos]
    return row


def _edited(before, op, stamp):
    index, changes = op[1:3]
    if (
        type(index) is not int
        or not 0 <= index < len(before)
        or not isinstance(changes, dict)
    ):
        raise ValueError("Invalid edit")
    row = before[index] | {"snapshot": stamp} | changes
    if op[0] == "parents":
        pos = op[3]
        if (
            type(pos) is not int
            or not 0 <= pos < len(row)
            or not isinstance(changes.get("parents"), list)
        ):
            raise ValueError("Invalid parent field")
        parents = []
        for value in changes["parents"]:
            if type(value) is int and 0 <= index + value < len(before):
                parent = before[index + value]
                if parent["kind"] != "commit" or parent["project"] != row["project"]:
                    raise ValueError("Invalid parent source")
                value = parent["ref"]
            if not isinstance(value, str):
                raise TypeError("Invalid parent link")
            parents.append(value)
        row.pop("parents")
        fields = list(row.items())
        fields.insert(pos, ("parents", parents))
        row = dict(fields)
    return row


def _encode(before, after):
    indexes = {_key(row): i for i, row in enumerate(before)}
    ids = {_identity(r): i for i, r in enumerate(before)}
    stamp = after[0]["snapshot"]
    ops = []
    reused = 0
    for row in after:
        i = indexes.get(_key(row))
        if i is None or row["snapshot"] != stamp:
            old = ids.get(_identity(row))
            ops.append(
                _edit(before, old, row, stamp, ids)
                if old is not None and row["snapshot"] == stamp
                else row
            )
        else:
            reused += 1
            if (
                ops
                and isinstance(ops[-1], list)
                and len(ops[-1]) == 2
                and sum(ops[-1]) == i
            ):
                ops[-1][1] += 1
            else:
                ops.append([i, 1])
    return [stamp, ops], reused


def _expand(before, payload):
    stamp, ops = payload
    if (
        not isinstance(stamp, str)
        or len(stamp) > 128
        or not isinstance(ops, list)
        or not 0 < len(ops) <= MAX_ROWS
    ):
        raise ValueError("Invalid delta")
    rows = []
    total = 0
    for op in ops:
        if isinstance(op, dict):
            additions = (op,)
        elif isinstance(op, list) and (
            (len(op) == 3 and op[0] == "edit") or (len(op) == 4 and op[0] == "parents")
        ):
            additions = (_edited(before, op, stamp),)
        else:
            if (
                not isinstance(op, list)
                or len(op) != 2
                or any(type(x) is not int for x in op)
            ):
                raise ValueError("Invalid copy range")
            start, count = op
            if start < 0 or count <= 0 or start + count > len(before):
                raise ValueError("Copy outside base")
            additions = (
                before[i] | {"snapshot": stamp} for i in range(start, start + count)
            )
        for row in additions:
            total += len(dump(row).encode()) + 1
            if total > MAX_RAW or len(rows) >= MAX_ROWS:
                raise ValueError("Oversized reconstruction")
            rows.append(row)
    return rows


def create(base, archive, output):
    old = _read(base)
    new = _read(archive)
    before = decode(old)
    after = decode(new)
    payload, reused = _encode(before, after)
    rebuilt = _expand(before, payload)
    if len(after) != len(rebuilt) or any(
        dump(a) != dump(b) for a, b in zip(after, rebuilt, strict=True)
    ):
        raise ValueError("Reconstruction mismatch")
    instructions = dump(payload).encode()
    if len(instructions) > MAX_RAW:
        raise ValueError("Oversized instructions")
    target = sha256(new)
    data = (
        MAGIC
        + sha256(old).digest()
        + target.digest()
        + zstd.ZstdCompressor(level=12, write_checksum=True).compress(instructions)
    )
    if len(data) > MAX_FILE:
        raise ValueError("Oversized delta")
    with TemporaryDirectory(dir=output.parent) as tmp:
        staged = Path(tmp) / "transfer"
        staged.write_bytes(data)
        os.link(staged, output)
    return {
        "base_sha256": sha256(old).hexdigest(),
        "target_sha256": target.hexdigest(),
        "target_bytes": len(new),
        "bytes": len(data),
        "reused": reused,
        "literal": sum(isinstance(op, dict) for op in payload[1]),
        "edited": sum(isinstance(op, list) and len(op) > 2 for op in payload[1]),
    }


def apply(base, patch, output, expected, *, prior=()):
    """Only install a byte-identical file for the independently trusted target digest."""
    if not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError("Expected a trusted target SHA-256")
    data = _read(patch)
    if not data.startswith(MAGIC) or data[40:72].hex() != expected:
        raise ValueError("Wrong delta target")
    old = _read(base)
    # Prior patches are authenticated by the caller. Only the final archive
    # needs XZ recompression, and its digest must match the requested release.
    previous = sha256(old).digest()
    rows = None
    for item in (*prior, data):
        if not item.startswith(MAGIC) or item[8:40] != previous:
            raise ValueError("Wrong base snapshot")
        previous = item[40:72]
        try:
            frame = item[72:]
            if not 0 < zstd.frame_content_size(frame) <= MAX_RAW:
                raise ValueError("Invalid transfer length")
            raw = zstd.ZstdDecompressor(max_window_size=MAX_RAW).decompress(
                frame, allow_extra_data=False
            )
            rows = _expand(decode(old) if rows is None else rows, json.loads(raw))
        except (zstd.ZstdError, TypeError, RecursionError) as exc:
            raise ValueError("Invalid transfer") from exc
    with TemporaryDirectory(dir=output.parent) as tmp:
        staged = Path(tmp) / "reconstructed.cart"
        write_new(staged, rows)
        restored = _read(staged)
        if sha256(restored).hexdigest() != expected:
            raise ValueError(
                "Target digest mismatch. Use the complete verified archive."
            )
        os.link(staged, output)
    return {"sha256": expected, "bytes": len(restored), "verified": len(rows)}
