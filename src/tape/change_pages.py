"""Version 1 of the Bell Below state change index. Bit order is part of the format."""

from hashlib import sha256

import numpy as np
import zstandard as zstd

from .recall import fields

PAGE = 768
NUMERIC = (
    "state.player.hp",
    "state.player.max_hp",
    "state.player.gold",
    "state.inventory.potion",
    "state.inventory.key",
    "state.inventory.coin",
    "state.inventory.bell",
)
PATHS = NUMERIC + (
    "state.player.location",
    "state.inventory",
    "state.world.inn",
    "state.world.well",
    "state.world.vault",
    "state.vault_open",
    "state.oath",
    "state.bell_rung",
)
PATHS_SET = frozenset(PATHS)
FILTERS = tuple((path, "any") for path in PATHS) + tuple(
    (path, kind) for path in NUMERIC for kind in ("increase", "decrease")
)
BITS = {query: 1 << i for i, query in enumerate(FILTERS)}

# Bits 29..31 are optional. Zero means consult the original record.
# If any item changed, nonzero codes give its new count plus one.
COUNT_SHIFT = 29
# Stable codes only on location changes with no simultaneous item change.
# Earlier writers left these bits at zero. Earlier readers ignore them.
LOCATION = "state.player.location"
PLACES = {"inn": 1, "well": 2, "vault": 3}
ITEMS = {
    path: path.split(".")[-1] for path in NUMERIC if path.startswith("state.inventory.")
}
ITEM_BITS = sum(BITS[path, "any"] for path in ITEMS)


def _inventory(state):
    bag = state.get("inventory")
    if not isinstance(bag, dict) or any(
        type(v) is not int or v < 0 for v in bag.values()
    ):
        raise ValueError("Invalid inventory")
    return bag


def value(state, field):
    """Read one indexed field from a verified state using the same inventory rules."""
    if field == "state.inventory":
        return {k: v for k, v in _inventory(state).items() if v}
    if field.startswith("state.inventory."):
        return _inventory(state).get(field.rsplit(".", 1)[1], 0)
    result = state
    for name in field.split(".")[1:]:
        result = result[name]
    return result


def project(state, *, values=None):
    """Normalize a private field map, optionally reusing the directory's traversal."""
    bag = _inventory(state)
    if values is None:
        values = dict(fields(state, "state"))
    values["state.inventory"] = {k: v for k, v in bag.items() if v}
    for path, item in ITEMS.items():
        values[path] = bag.get(item, 0)
    if not PATHS_SET.issubset(values):
        raise ValueError("Incomplete campaign state")
    return values


def mask(previous, current):
    flags = 0
    count = None
    for path in PATHS:
        old, new = previous[path], current[path]
        if type(old) is type(new) and old == new:
            continue
        flags |= BITS[path, "any"]
        if path in ITEMS:
            count = new if count is None or count == new else -1
        if path in NUMERIC and type(old) is int and type(new) is int:
            flags |= BITS[path, "increase" if new > old else "decrease"]
    if count is not None and 0 <= count <= 6:
        flags |= (count + 1) << COUNT_SHIFT
    if flags & BITS[LOCATION, "any"] and not flags & ITEM_BITS:
        flags |= PLACES.get(current[LOCATION], 0) << COUNT_SHIFT
    return flags


def digest(start, data):
    return sha256(start.to_bytes(8, "little") + data).digest()


def append(tape, turn, state):
    current = project(state)
    flags = 0
    if turn:
        previous_turn, previous = tape.change_tail
        if previous_turn != turn - 1:
            # A reopen or rollback invalidates the writer's projection.
            previous = project(tape.recall(turn)["value"]["state"])
        flags = mask(previous, current)
    start = turn - turn % PAGE
    data = b"R"
    if turn > start:
        row = tape.db.execute(
            "SELECT data,digest FROM visual_changes_v1 WHERE start=?", (start,)
        ).fetchone()
        if (
            row is None
            or len(row[0]) != 1 + 4 * (turn - start)
            or row[0][:1] != b"R"
            or digest(start, row[0]) != row[1]
        ):
            raise ValueError("Invalid active change page")
        data = row[0]
    data += flags.to_bytes(4, "little")
    if turn - start + 1 == PAGE:
        data = b"Z" + zstd.ZstdCompressor(level=3).compress(data[1:])
    tape.db.execute(
        "INSERT OR REPLACE INTO visual_changes_v1 VALUES(?,?,?)",
        (start, data, digest(start, data)),
    )
    tape.change_tail = turn, current


def read(tape, since, end):
    with tape.cv:
        tape._check()
        if not 0 <= since <= end <= tape.last:
            raise ValueError("Invalid change bounds")
        first = since - since % PAGE
        masks = bytearray()
        for start, data, checksum in tape.db.execute(
            "SELECT start,data,digest FROM visual_changes_v1 WHERE start>=? AND start<? ORDER BY start",
            (first, end),
        ):
            if start != first + len(masks) // 4 or digest(start, data) != checksum:
                raise ValueError("Invalid change page")
            payload = data[1:]
            if data[:1] == b"Z":
                if zstd.frame_content_size(payload) != 4 * PAGE:
                    raise ValueError("Invalid change page size")
                payload = zstd.ZstdDecompressor().decompress(
                    payload, allow_extra_data=False
                )
            elif data[:1] != b"R" or len(payload) >= 4 * PAGE:
                raise ValueError("Invalid change page encoding")
            count = min(PAGE, tape.last - start)
            if (
                len(payload) % 4
                or len(payload) < 4 * count
                or (not tape.read_only and len(payload) != 4 * count)
            ):
                raise ValueError("Truncated change page")
            masks.extend(payload)
        if first + len(masks) // 4 < end:
            raise ValueError("Missing change page")
        return np.frombuffer(masks, dtype="<u4")[since - first : end - first]
