"""Immutable GitHub v2 and indexed v3 snapshots. Four ordered JSON records per verified frame."""

import json
import random
from bisect import bisect_left
from hashlib import sha256
from pathlib import Path
from struct import Struct

import numpy as np
import zstandard as zstd

from .event_pages import dump

MAGIC = b"TAPEGH02"
INDEXED = b"TAPEGH03"
DENSE = b"TAPEGH04"
COUNT = Struct("<I")
REF = Struct(">8sI")
HEADER = Struct("<8sII")
ENTRY = Struct("<I32s")
WIDTH = 4
DICTIONARY = 65536
MAX_FRAME = 16 << 20
MAX_RAW = 512 << 20
MAX_FILE = 128 << 20
MAX_ROWS = 1_000_000


def version(path):
    with Path(path).open("rb") as f:
        return {MAGIC: 2, INDEXED: 3, DENSE: 4}.get(f.read(len(MAGIC)), 1)


def compact(path):
    return version(path) in (2, 3)


def _key(project, ref):
    return sha256(dump([project.lower(), ref]).encode()).digest()[:8]


def _index(rows):
    # Sorted by locator hash then ordinal. Preserve ambiguous duplicates.
    entries = sorted(
        REF.pack(_key(row["project"], row["ref"]), i)
        for i, row in enumerate(rows)
        if row["kind"] in ("issue", "pr")
    )
    return COUNT.pack(len(entries)) + b"".join(entries)


def _dictionary(raw):
    if len(raw) < 128 or sum(map(len, raw)) < 8 * DICTIONARY:
        return b""
    sample = random.Random(42).sample(raw, min(8192, len(raw)))
    try:
        return zstd.train_dictionary(DICTIONARY, sample).as_bytes()
    except zstd.ZstdError:
        # Tiny or homogeneous snapshots can have too few distinct samples.
        return b""


def write_new(path, rows, *, indexed=False):
    """Write only to a fresh staging path. The caller verifies before publication."""
    if not 0 < len(rows) <= MAX_ROWS:
        raise ValueError("Unsupported snapshot count")
    raw = [dump(r).encode() for r in rows]
    if sum(map(len, raw)) + len(raw) > MAX_RAW:
        raise ValueError("Snapshot too large")
    dictionary = _dictionary(raw)
    codec = zstd.ZstdCompressor(
        level=3,
        write_checksum=True,
        dict_data=zstd.ZstdCompressionDict(dictionary) if dictionary else None,
    )
    magic = INDEXED if indexed else MAGIC
    directory = bytearray(HEADER.pack(magic, len(rows), len(dictionary)) + dictionary)
    if indexed:
        directory.extend(_index(rows))
    frames = []
    size = len(directory) + 32
    for i in range(0, len(raw), WIDTH):
        block = b"\n".join(raw[i : i + WIDTH])
        if len(block) > MAX_FRAME:
            raise ValueError("Oversized GitHub record group")
        frame = codec.compress(block)
        size += ENTRY.size + len(frame)
        if size > MAX_FILE:
            raise ValueError("Archive too large")
        directory.extend(ENTRY.pack(len(frame), sha256(block).digest()))
        frames.append(frame)
    with Path(path).open("xb") as f:
        f.write(directory)
        f.write(sha256(directory).digest())
        f.writelines(frames)


class Snapshot:
    """Read the bounded directory once. Verify a group before exposing any row."""

    def __init__(self, path):
        with Path(path).open("rb") as f:
            data = f.read(MAX_FILE + 1)
        self._parse(data)

    @classmethod
    def from_bytes(cls, data, *, selective=False):
        """Keep the same immutable bytes the caller checked against the manifest."""
        if not isinstance(data, bytes):
            raise TypeError("Expected immutable archive bytes")
        snapshot = cls.__new__(cls)
        snapshot._parse(data, selective=selective)
        return snapshot

    def _parse(self, data, *, selective=False):
        if not HEADER.size <= len(data) <= MAX_FILE:
            raise ValueError("Invalid GitHub archive size")
        magic, count, length = HEADER.unpack_from(data)
        if (
            magic not in (MAGIC, INDEXED)
            or not 0 < count <= MAX_ROWS
            or length > DICTIONARY
        ):
            raise ValueError("Invalid GitHub header")
        groups = (count + WIDTH - 1) // WIDTH
        dict_end = HEADER.size + length
        start = dict_end
        self.indexed = magic == INDEXED
        if self.indexed:
            if start + COUNT.size > len(data):
                raise ValueError("Truncated reference index")
            (self.references,) = COUNT.unpack_from(data, start)
            if self.references > count:
                raise ValueError("Invalid reference count")
            self.index_start = start + COUNT.size
            start = self.index_start + REF.size * self.references
        end = start + ENTRY.size * groups
        if end + 32 > len(data) or sha256(data[:end]).digest() != data[end : end + 32]:
            raise ValueError("Corrupt GitHub directory")
        self.index_bytes = memoryview(data)[dict_end:start]
        self.count = count
        self.data = memoryview(data)
        self.pages = []
        offset = end + 32
        total = count - groups  # Newline separators in the uncompressed groups.
        try:
            dictionary = (
                zstd.ZstdCompressionDict(data[HEADER.size : dict_end])
                if length
                else None
            )
            self.decoder = zstd.ZstdDecompressor(
                dict_data=dictionary, max_window_size=MAX_FRAME
            )
            if selective and self.indexed:
                # Only for exact reads of an authenticated artifact. All compressed
                # ranges must fit. Bound decoded bytes as groups are requested.
                sizes = np.ndarray(
                    (groups,),
                    dtype="<u4",
                    buffer=data,
                    offset=start,
                    strides=(ENTRY.size,),
                )
                bounds = np.empty(groups + 1, dtype=np.int64)
                bounds[0] = offset
                np.cumsum(sizes, dtype=np.int64, out=bounds[1:])
                bounds[1:] += offset
                if bounds[-1] != len(data) or not sizes.all():
                    raise ValueError("Invalid GitHub frame boundaries")
                self._bounds = bounds
                self._entries = start
                self._remaining = MAX_RAW - total
                self._checked = set()
                return
            for size, checksum in ENTRY.iter_unpack(self.data[start:end]):
                after = offset + size
                if not size or after > len(data):
                    raise ValueError("Truncated GitHub frame")
                frame = self.data[offset:after]
                n = zstd.frame_content_size(frame)
                total += n
                if not 0 < n <= MAX_FRAME or total > MAX_RAW:
                    raise ValueError("Invalid GitHub expansion size")
                self.pages.append((offset, after, checksum))
                offset = after
        except zstd.ZstdError as exc:
            raise ValueError("Invalid GitHub compression data") from exc
        if offset != len(data):
            raise ValueError("Unexpected trailing bytes")

    def validate_index(self, rows):
        if self.indexed and self.index_bytes != _index(rows):
            raise ValueError("Inconsistent GitHub reference index")

    def lookup(self, project, number):
        """Select issue/PR rows, confirming full identity for every candidate."""
        target = (project.lower(), number)

        def matches(row):
            return (
                row["kind"] in ("issue", "pr")
                and (row["project"].lower(), row["ref"]) == target
            )

        if not self.indexed:
            return [row for row in self if matches(row)]
        key = _key(*target)

        def entry(i):
            return REF.unpack_from(self.data, self.index_start + i * REF.size)

        pos = bisect_left(range(self.references), key, key=lambda i: entry(i)[0])
        found = []
        while pos < self.references:
            candidate, ordinal = entry(pos)
            if candidate != key:
                break
            if ordinal >= self.count:
                raise ValueError("Invalid reference ordinal")
            row = self[ordinal]
            if (
                row["kind"] not in ("issue", "pr")
                or _key(row["project"], row["ref"]) != candidate
            ):
                raise ValueError("Inconsistent GitHub reference")
            if matches(row):
                found.append(row)
            pos += 1
        return found

    def __len__(self):
        return self.count

    def _block(self, group):
        try:
            if self.pages:
                start, end, checksum = self.pages[group]
            else:
                start, end = self._bounds[group : group + 2]
                _, checksum = ENTRY.unpack_from(
                    self.data, self._entries + group * ENTRY.size
                )
                if group not in self._checked:
                    n = zstd.frame_content_size(self.data[start:end])
                    if not 0 < n <= min(MAX_FRAME, self._remaining):
                        raise ValueError("Invalid GitHub expansion size")
                    self._remaining -= n
                    self._checked.add(group)
            block = self.decoder.decompress(
                self.data[start:end], allow_extra_data=False
            )
        except zstd.ZstdError as exc:
            raise ValueError("Corrupt GitHub frame") from exc
        if sha256(block).digest() != checksum:
            raise ValueError("Invalid GitHub group digest")
        lines = block.split(b"\n")
        if len(lines) != min(WIDTH, self.count - group * WIDTH):
            raise ValueError("Invalid GitHub group length")
        return lines

    def __getitem__(self, i):
        if type(i) is not int or not 0 <= i < self.count:
            raise IndexError(i)
        group, slot = divmod(i, WIDTH)
        return json.loads(self._block(group)[slot])

    def __iter__(self):
        for group in range((self.count + WIDTH - 1) // WIDTH):
            for line in self._block(group):
                yield json.loads(line)
