"""Single-owner durable event batches with an in-memory ordinal index."""

import json
import sqlite3
import zlib
from array import array
from bisect import insort
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np
import zstandard as zstd

from .campaign import dump
from .event_feed import argument_tag, event_tags
from .live import (
    CAPACITY,
    PAGE,
    _decode_packed,
    _decode_splice,
    _number,
    _pack_segment,
    _unpack_zstd,
    _verify,
)
from .vt_native import LiveEncoder


def _dictionary(raw):
    return zstd.ZstdCompressionDict(raw, dict_type=zstd.DICT_TYPE_RAWCONTENT)


class _SeekPage:
    """The first record is the dictionary. All other frames decode independently."""

    def __init__(self, data, offsets):
        self.data = data
        self.offsets = offsets
        self.decoder = None

    def __getitem__(self, slot):
        if slot == 0:
            return self.data[: self.offsets[1]]
        if self.decoder is None:
            self.decoder = zstd.ZstdDecompressor(dict_data=_dictionary(self[0]))
        frame = self.data[self.offsets[slot] : self.offsets[slot + 1]]
        if not 0 < zstd.frame_content_size(frame) <= CAPACITY:
            raise ValueError("Invalid event frame")
        return self.decoder.decompress(frame, allow_extra_data=False)


class EventPages:
    """One writer per file. Each append commits one independent page of 1..64 events."""

    def __init__(self, path, *, codec="zstd", cache_pages=32, read_only=False):
        if (
            codec not in ("zstd", "splice", "seek")
            or type(cache_pages) is not int
            or cache_pages < 0
        ):
            raise ValueError("Invalid page settings")
        self.codec = codec
        self.encoder = None
        self.compressor = zstd.ZstdCompressor(level=3)
        self.index = defaultdict(list)
        self._seek = {}
        self.complete = {}
        self.last = 0
        self._labels = lru_cache(maxsize=256)(tuple)
        self.page = lru_cache(maxsize=cache_pages)(self._read)
        self.read_only = read_only
        self.db = (
            sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
            if read_only
            else sqlite3.connect(path)
        )
        try:
            if not read_only:
                self.db.execute("""CREATE TABLE IF NOT EXISTS event_pages(
              start INTEGER PRIMARY KEY, directory BLOB NOT NULL, digest BLOB NOT NULL, data BLOB NOT NULL)""")
            for start, meta, digest in self.db.execute(
                "SELECT start,directory,digest FROM event_pages ORDER BY start"
            ):
                self._index(start, *self._directory(start, meta, digest))
        except Exception:
            self.close()
            raise

    @staticmethod
    def _directory(start, meta, digest):
        _verify(start.to_bytes(8, "little") + meta, digest)
        return json.loads(zstd.ZstdDecompressor().decompress(meta))

    def _index(self, start, codec, count, checksum, author, items):
        if start != self.last + 1:
            raise ValueError("Page sequence gap")
        if codec == "seek":
            offsets = array("I", [0])
            groups = []
            for _, tags, _, length in items:
                offsets.append(offsets[-1] + length)
                groups.append(self._labels(tuple(tags)))
            self._seek[start] = (author, groups, offsets, bytes.fromhex(checksum))
        for slot, (tick, tags, *_) in enumerate(items):
            key = (author, tags[1])
            status = (
                True
                if tags[1] + ":ok" in tags
                else False
                if tags[1] + ":fail" in tags
                else None
            )
            args = [t for t in tags if t.startswith("arg:")]
            labels = {t.rsplit(":", 1)[0] for t in args}
            if status is not None:
                labels.add("outcome")
            if key in self.complete:
                self.complete[key].intersection_update(labels)
            else:
                self.complete[key] = labels
            self.last += 1
            loc = (tick, self.last, start, slot)
            for success in (None, status) if status is not None else (None,):
                for arg in [None, *args]:
                    insort(self.index[author, tags[1], success, arg], loc)

    def append(self, events, *, author, tool_output=None):
        if self.read_only:
            raise PermissionError("Read-only event archive")
        if (
            not isinstance(author, str)
            or not 1 <= len(author) <= 100
            or not 1 <= len(events) <= 64
        ):
            raise ValueError("Invalid author or batch size")
        start = self.last + 1
        items = []
        rows = []
        for event in events:
            tick = _number(event["time_ms"])
            tags = event["concepts"]
            value = event["value"]
            raw = dump(value).encode()
            if len(raw) > CAPACITY or json.loads(raw) != value:
                raise ValueError("Invalid event")
            if (
                not tags
                or tags != event_tags(tags[0], value["action"], value.get("success"))
                or not isinstance(value["state"], dict)
                or not isinstance(value["undo"], dict)
                or not value["undo"].keys() <= value["state"].keys()
                or "outcome" not in value
            ):
                raise ValueError("Inconsistent event metadata")
            rows.append(
                (
                    len(rows),
                    raw,
                    sha256(raw).digest() if self.codec == "splice" else None,
                )
            )
            items.append([tick, tags, len(raw)])
        codec = self.codec
        plain = b"\n".join(row[1] for row in rows)
        if codec == "seek":
            anchor = rows[0][1]
            compressor = zstd.ZstdCompressor(
                dict_data=_dictionary(anchor), level=3, write_checksum=True
            )
            frames = [anchor] + [compressor.compress(row[1]) for row in rows[1:]]
            for item, frame in zip(items, frames, strict=True):
                item.append(len(frame))
            count = len(rows)
            payload = b"".join(frames)
        elif codec == "zstd":
            payload = self.compressor.compress(plain)
            count = len(rows)
        else:
            if self.encoder is None:
                self.encoder = LiveEncoder(PAGE, PAGE, quality=100)
            payload, count, updates, codec = _pack_segment(self.encoder, rows, codec)
            for item, (_, _, fix, _) in zip(items, updates, strict=True):
                item.append(fix.hex())
        checksum = sha256(payload if codec == "seek" else plain).hexdigest()
        meta = self.compressor.compress(
            dump([codec, count, checksum, author, items]).encode()
        )
        digest = sha256(start.to_bytes(8, "little") + meta).digest()
        with self.db:
            self.db.execute(
                "INSERT INTO event_pages VALUES(?,?,?,?)",
                (start, meta, digest, payload),
            )
            if tool_output is not None:
                self.db.execute("""CREATE TABLE IF NOT EXISTS tool_outputs(
                    turn INTEGER PRIMARY KEY, data BLOB NOT NULL)""")
                self.db.execute(
                    "INSERT INTO tool_outputs VALUES(?,?)",
                    (start - 1, self.compressor.compress(tool_output)),
                )
        self._index(start, codec, count, checksum, author, items)
        return list(range(start, self.last + 1))

    def _read(self, start):
        if start in self._seek:
            author, groups, offsets, digest = self._seek[start]
            data = self.db.execute(
                "SELECT data FROM event_pages WHERE start=?", (start,)
            ).fetchone()[0]
            _verify(data, digest)
            return author, groups, _SeekPage(data, offsets)
        meta, digest, data = self.db.execute(
            "SELECT directory,digest,data FROM event_pages WHERE start=?", (start,)
        ).fetchone()
        codec, count, checksum, author, items = self._directory(start, meta, digest)
        if codec == "zstd":
            values = _unpack_zstd(data, count)
        else:
            decoded = (_decode_splice if codec == "splice" else _decode_packed)(
                data, count
            )
            values = []
            offset = 0
            for _, _, size, fix in items:
                raw = decoded[offset : offset + size]
                if fix:
                    raw = np.bitwise_xor(
                        raw,
                        np.frombuffer(
                            zlib.decompress(bytes.fromhex(fix)), dtype=np.uint8
                        ),
                    )
                values.append(raw.tobytes())
                offset += size
        _verify(b"\n".join(values), bytes.fromhex(checksum))
        # Repeated tag sets can occupy more RAM than the compressed database.
        # Keep immutable groups and give each caller a separate mutable list.
        groups = [self._labels(tuple(item[1])) for item in items]
        return author, groups, values

    def recall_event(
        self, *, concept, author, occurrence=None, success=None, argument=None
    ):
        if success is not None and type(success) is not bool:
            raise ValueError("Expected a boolean outcome")
        labels = self.complete[author, concept]
        if success is not None and "outcome" not in labels:
            raise ValueError("Missing outcomes")
        tag = None
        if argument is not None:
            prefix, tag = argument_tag(argument)
            if prefix[:-1] not in labels:
                raise ValueError("Missing argument labels")
        matches = self.index.get((author, concept, success, tag), ())
        if occurrence is not None and not _number(occurrence):
            raise ValueError("Expected a positive occurrence")
        try:
            tick, ident, start, slot = matches[
                -1 if occurrence is None else occurrence - 1
            ]
        except IndexError:
            raise KeyError(concept) from None
        agent, groups, values = self.page(start)
        return {
            "id": ident,
            "agent": agent,
            "time_ms": tick,
            "concepts": list(groups[slot]),
            "value": json.loads(values[slot]),
        }

    def close(self):
        self.page.cache_clear()
        self._labels.cache_clear()
        self.db.close()
        if self.encoder:
            self.encoder.close()
            self.encoder = None
