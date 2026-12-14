"""Reversible byte columns for a short group of compact JSON records.

Raw JSON contains no literal control bytes. Reserve 1 for sixteen lowercase
hex digits and 2 for a byte in decimal notation. Field boundaries are a
layout hint only. The decoder reproduces the original bytes without parsing.
"""

import re
from itertools import pairwise
from os.path import commonprefix
from struct import Struct

from .vt_native import pack_columns

_BINARY = Struct("<BBQ")
_WALK = Struct("<BQQ")
_FIELD = re.compile(rb'"[^"\\]*":')
_NUMBER = re.compile(rb"[0-9a-f]{16}|[0-9]{1,3}")
_MARKER = re.compile(rb"[\x01\x02]")
_DECIMAL = tuple(str(i).encode() for i in range(256))
_RAMP = bytes(range(256)) * 2
_PAIRS = tuple(bytes((i & 15, i >> 4)) for i in range(256))


def _split(raw):
    values = bytearray()

    def move(match):
        word = match[0]
        if len(word) == 16:
            values.extend(bytes.fromhex(word.decode("ascii")))
            return b"\1"
        if len(word) > 1 and word.startswith(b"0"):
            return word
        n = int(word)
        if n > 255:
            return word
        values.append(n)
        return b"\2"

    pattern = _NUMBER.sub(move, raw)
    starts = [0, *(m.start() for m in _FIELD.finditer(pattern)), len(pattern)]
    return [pattern[i:j] for i, j in pairwise(starts)], values


def _plane(rows):
    """Align a stable suffix when optional fields shift later columns.

    Across adjacent rows of different lengths, score each suffix byte by
    the equalities gained from the right minus those lost from the left.
    Write the rotation only if it saves bytes including the mode and length.
    """
    plain = _plain_plane(rows)
    shortest = min(map(len, rows))
    if not shortest or shortest == plain[0]:
        return plain
    pairs = [(a, b) for a, b in pairwise(rows) if len(a) != len(b)]
    score = best = suffix = 0
    for k in range(1, shortest + 1):
        score += sum(
            (a[-k] == b[-k]) - (a[shortest - k] == b[shortest - k]) for a, b in pairs
        )
        if score > best:
            best, suffix = score, k
    if suffix:
        rotated = _plain_plane([row[-suffix:] + row[:-suffix] for row in rows])
        if len(rotated) + 2 < len(plain):
            rotated[1:1] = bytes((3, suffix))
            return rotated
    return plain


def _plain_plane(rows):
    width = max(map(len, rows))
    output = bytearray([width])
    data = b""
    for column in zip(*(row.ljust(width, b"\xff") for row in rows), strict=True):
        previous = data
        data = bytes(column)
        if data.count(data[0]) == len(data):
            output.extend((0, data[0]))
            continue
        # A single 64-bit mask locates every change in a temporal column.
        changes = [0] + [i for i in range(1, len(data)) if data[i] != data[i - 1]]
        # Equal transitions in adjacent fields can encode an exact byte offset.
        if previous and len(data) > 1:
            delta = (data[0] - previous[0]) & 255
            if all((a - b) & 255 == delta for a, b in zip(data, previous, strict=True)):
                output.extend((4, delta))
                continue
        cost = min(len(data), 8 + len(changes))
        if cost > 10 and len(set(data)) == 2:
            output.extend((5, data[0], data[changes[1]]))
            output.extend(sum(1 << i for i in changes).to_bytes(8, "little"))
            continue
        if cost > 17 and all(abs(a - b) <= 1 for a, b in pairwise(data)):
            output.extend((6, data[0]))
            output.extend(sum(1 << i for i in changes).to_bytes(8, "little"))
            output.extend(
                sum(1 << i for i in changes[1:] if data[i] > data[i - 1]).to_bytes(
                    8, "little"
                )
            )
            continue
        # Four-bit offsets for a dense time series spanning at most 16 values.
        size = (len(data) + 1) // 2
        if size + 1 < cost and max(data) - min(data) <= 15:
            low = min(data)
            output.extend((7, low))
            output.extend(
                (v - low) | ((w - low) << 4)
                for v, w in zip(data[::2], data[1::2] + bytes([low]), strict=False)
            )
            continue
        if len(changes) + 8 < len(data):
            output.append(2)
            output.extend(sum(1 << i for i in changes).to_bytes(8, "little"))
            output.extend(data[i] for i in changes)
        else:
            output.append(1)
            output.extend(data)
    return output


def pack(rows, limit, base=()):
    """Return one padded picture body or None to retain the row layout."""
    if not 1 <= len(rows) <= 64:
        raise ValueError("Expected 1 to 64 turns")
    if len(base) > 255:
        return None
    result = pack_columns(rows, limit, base)
    if result is not NotImplemented:
        return result
    return _pack_python(rows, limit, base)


def pack_anchor(rows, limit, base, seed):
    """Preserve the first dictionary's IDs, then add all observed fragments."""
    result = _pack_python(rows, limit, extra=seed, initial=base)
    return result if result and result[0] > len(base) else None


def _pack_python(rows, limit, base=(), *, extra=(), initial=()):
    patterns, values = zip(*map(_split, rows), strict=True)
    if max(map(len, patterns)) > 255 or max(map(len, values)) > 255:
        return None
    words = {word for row in patterns for word in row}.union(extra)
    table = list(initial) + sorted(words.difference(base, initial))
    if len(table) + len(base) > 255:
        return None
    ids = {word: i for i, word in enumerate((*base, *table))}
    previous = b""
    result = bytearray([len(table)])
    for i, word in enumerate(table):
        prefix = min(255, len(commonprefix((previous, word))))
        # A nonzero prefix on the first addition points into the shared table.
        if not i and base:
            lengths = [min(255, len(commonprefix((entry, word)))) for entry in base]
            best = max(lengths)
            if best > 1:
                prefix = best
        result.append(prefix)
        if not i and prefix:
            result.append(lengths.index(prefix))
        result.extend(word[prefix:])
        result.append(0)
        previous = word
    result.extend(_plane([bytes(ids[word] for word in row) for row in patterns]))
    result.extend(_plane(values))
    if len(result) > limit:
        return None
    return bytes(result).ljust(limit, b"\0")


def _plane_at(data, pos, count):
    width = data[pos]
    pos += 1
    suffix = 0
    if width and data[pos] == 3:
        suffix = data[pos + 1]
        if not 1 <= suffix <= width:
            raise ValueError("Invalid column rotation")
        pos += 2
    columns = []
    for _ in range(width):
        mode = data[pos]
        pos += 1
        if mode == 4:
            if not columns or pos >= len(data):
                raise ValueError("Missing offset source or delta")
            mask, source = columns[-1]
            delta = data[pos]
            pos += 1
            columns.append((mask, source.translate(_RAMP[delta : delta + 256])))
            continue
        if mode in (5, 6):
            layout = _BINARY if mode == 5 else _WALK
            if pos + layout.size > len(data):
                raise ValueError("Truncated temporal column")
            if mode == 5:
                first, second, mask = _BINARY.unpack_from(data, pos)
            else:
                first, mask, up = _WALK.unpack_from(data, pos)
            pos += layout.size
            if not mask & 1 or mask >> count or mask == 1:
                raise ValueError("Invalid change mask")
            if mode == 5:
                # Every change must alternate between the two stored bytes.
                values = (bytes((first, second)) * 32)[: mask.bit_count()]
            else:
                if up & 1 or up & ~mask:
                    raise ValueError("Invalid step mask")
                values = bytearray([first])
                remaining = mask - 1
                while remaining:
                    bit = remaining & -remaining
                    values.append(values[-1] + (1 if bit & up else -1))
                    remaining -= bit
                values = bytes(values)
            columns.append((mask, values))
            continue
        if mode == 7:
            end = pos + 1 + (count + 1) // 2
            if end > len(data) or (count % 2 and data[end - 1] >> 4):
                raise ValueError("Invalid four-bit column")
            low = data[pos]
            pairs = data[pos + 1 : end]
            offsets = b"".join(map(_PAIRS.__getitem__, pairs))
            if low > 240 and max(offsets) + low > 255:
                raise ValueError("Four-bit column overflow")
            values = offsets.translate(_RAMP[low : low + 256])
            columns.append((0, values[:count]))
            pos = end
            continue
        if mode == 2:
            mask = int.from_bytes(data[pos : pos + 8], "little")
            pos += 8
            if not mask & 1 or mask >> count:
                raise ValueError("Invalid change mask")
            size = mask.bit_count()
        elif mode in (0, 1):
            mask = 0
            size = count if mode else 1
        else:
            raise ValueError("Invalid column encoding")
        values = data[pos : pos + size]
        pos += size
        if mode == 0:
            values *= count
        columns.append((mask, values))
    return columns, suffix, pos


def _row(columns, i):
    # The number of changes through i gives the current one-based rank.
    through = (1 << (i + 1)) - 1
    return bytes(
        values[(mask & through).bit_count() - 1 if mask else i]
        for mask, values in columns
    )


class Page:
    """Look up one turn by rank without expanding the other JSON records."""

    def __init__(self, data, count, base=(), *, expand=None):
        self._expand = expand if expand is not None else self.expand_text
        self.count = count
        self.table = list(base)
        if len(base) + data[0] > 255:
            raise ValueError("Too many field fragments")
        pos = 1
        previous = b""
        for i in range(data[0]):
            prefix = data[pos]
            if not i and prefix:
                pos += 1
                if pos >= len(data) or data[pos] >= len(base):
                    raise ValueError("Invalid shared prefix")
                previous = base[data[pos]]
            end = data.index(0, pos + 1)
            if prefix > len(previous):
                raise ValueError("Invalid field prefix")
            previous = previous[:prefix] + data[pos + 1 : end]
            self.table.append(previous)
            pos = end + 1
        self.patterns, self.pattern_suffix, pos = _plane_at(data, pos, count)
        self.values, self.value_suffix, pos = _plane_at(data, pos, count)
        self.used = pos
        if data.count(0, pos) != len(data) - pos:
            raise ValueError("Invalid column lengths")

    def __len__(self):
        return self.count

    def __getitem__(self, i):
        if not 0 <= i < self.count:
            raise IndexError(i)
        pattern = _row(self.patterns, i)
        literal = _row(self.values, i)
        return self._restore(pattern, literal)

    def __iter__(self):
        def expand(columns):
            if not columns:
                return [b""] * self.count
            full = []
            for mask, values in columns:
                if mask:
                    changes = iter(values)
                    col = bytearray()
                    for i in range(self.count):
                        col.append(next(changes) if mask & (1 << i) else col[-1])
                    values = col
                full.append(values)
            return map(bytes, zip(*full, strict=True))

        return map(self._restore, expand(self.patterns), expand(self.values))

    def _restore(self, pattern, literal):
        pattern = pattern.rstrip(b"\xff")
        if self.pattern_suffix:
            k = self.pattern_suffix
            if k > len(pattern):
                raise ValueError("Short rotated pattern")
            pattern = pattern[k:] + pattern[:k]
        text = b"".join(map(self.table.__getitem__, pattern))
        # Fragment numbers can change on each append. Only the resolved bytes,
        # the entire literal plane row and its rotation determine this result.
        return self._expand(text, literal, self.value_suffix)

    @staticmethod
    def expand_text(text, literal, suffix):
        offset = 0

        def restore(match):
            nonlocal offset
            if match[0] == b"\1":
                offset += 8
                return literal[offset - 8 : offset].hex().encode("ascii")
            offset += 1
            return _DECIMAL[literal[offset - 1]]

        if suffix:
            # Literal 255 is legal, so only the pattern can tell us where padding starts.
            size = 8 * text.count(b"\1") + text.count(b"\2")
            k = suffix
            if not k <= size <= len(literal):
                raise ValueError("Short rotated literal")
            literal = literal[k:size] + literal[:k] + literal[size:]
        row = _MARKER.sub(restore, text)
        if offset > len(literal) or literal[offset:].strip(b"\xff"):
            raise ValueError("Invalid column payload")
        return row


def unpack(data, count, base=()):
    """Decode a complete verified picture for stream consumers."""
    return list(Page(data, count, base))
