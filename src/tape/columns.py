"""Independently compressed and verified fields for point queries on structured histories."""

import json
from hashlib import sha256
from pathlib import Path
from struct import Struct
from tempfile import NamedTemporaryFile

import numpy as np
import zstandard as zstd

from .campaign import dump
from .recall import Answer, Reader, fields

PREFIX = Struct("<4sI32s")
MISSING = object()


def _encode(values, compressor):
    dictionary = {}
    encoded = []
    same_width = True
    previous = MISSING
    raw = b""
    for i, v in enumerate(values):
        if i == 0 or not (
            v is previous
            or (
                type(v) in (int, str, bool)
                and type(v) is type(previous)
                and v == previous
            )
        ):
            raw = b"" if v is MISSING else dump(v).encode()
        previous = v
        if encoded and len(raw) != len(encoded[0]):
            same_width = False
        encoded.append(raw)
        if len(dictionary) <= 256:
            dictionary.setdefault(raw, len(dictionary))
    if len(dictionary) <= 256:
        spec = ["dict", [k.decode() for k in dictionary]]
        body = bytes(dictionary[k] for k in encoded)
    elif same_width:
        # Group the corresponding bytes of fixed-width values so shared prefixes
        # and sequential portions compress without special casing ID formats.
        width = len(encoded[0])
        matrix = np.frombuffer(b"".join(encoded), dtype=np.uint8).reshape(-1, width)
        spec = ["fixed", width]
        body = matrix.T.tobytes()
    else:
        lengths = np.array([len(v) for v in encoded], dtype="<u4")
        spec = ["variable", len(encoded)]
        body = lengths.tobytes() + b"".join(encoded)
    data = compressor.compress(body)
    return spec, len(data), sha256(data).hexdigest(), data


class Field:
    def __init__(self, spec, raw):
        self.kind, self.param = spec
        self.raw = raw
        if self.kind == "variable":
            self.ends = np.frombuffer(raw, dtype="<u4", count=self.param).cumsum()
        if self.kind == "fixed":
            self.count = len(raw) // self.param

    def value(self, t):
        if self.kind == "dict":
            data = self.param[self.raw[t]]
        elif self.kind == "fixed":
            data = self.raw[t :: self.count]
        else:
            offset = 4 * self.param
            a = offset + (int(self.ends[t - 1]) if t else 0)
            b = offset + int(self.ends[t])
            data = self.raw[a:b]
        return json.loads(data) if data else MISSING


class Columns:
    """TCL1. State columns plus one event per turn, or a complete event-list column."""

    @staticmethod
    def write(path, rows):
        if not rows:
            raise ValueError("No records")
        compressor = zstd.ZstdCompressor(level=9)
        directory = {}
        payload = []
        paths = set()

        def add(name, values):
            spec, length, digest, blob = _encode(values, compressor)
            directory[name] = [spec, length, digest]
            payload.append(blob)

        states = [s for s, _ in rows]
        logs = [log for _, log in rows]
        simple = all(len(log) == 1 and isinstance(log[0], dict) for log in logs)
        for scope, items in [
            ("state", states),
            ("event", [log[0] for log in logs] if simple else []),
        ]:
            for key in dict.fromkeys(k for item in items for k in item):
                name = scope + "." + key
                values = [item.get(key, MISSING) for item in items]
                add(name, values)
        if not simple:
            add("logs", logs)
        for state, log in rows:
            for obj, scope in [(state, "state")] + [(e, "event") for e in log]:
                paths.update(k for k, _ in fields(obj, scope))
        header = dump([len(rows), sorted(paths), directory]).encode()
        path = Path(path)
        tmp = None
        try:
            with NamedTemporaryFile(dir=path.parent, delete=False) as f:
                tmp = Path(f.name)
                f.write(PREFIX.pack(b"TCL1", len(header), sha256(header).digest()))
                f.write(header)
                f.writelines(payload)
            with Columns(tmp) as reader:
                for t, original in enumerate(rows):
                    if reader.recall(t) != original:
                        raise ValueError(f"Mismatch at turn {t}")
            tmp.replace(path)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)

    def __init__(self, path):
        self.file = Path(path).open("rb")
        try:
            prefix = self.file.read(PREFIX.size)
            if len(prefix) != PREFIX.size:
                raise ValueError("Incomplete archive")
            magic, size, digest = PREFIX.unpack(prefix)
            if magic != b"TCL1":
                raise ValueError("Expected TCL1")
            header = self.file.read(size)
            if sha256(header).digest() != digest:
                raise ValueError("Invalid directory")
            self.size, self.paths, entries = json.loads(header)
            self.directory = {}
            self.cache = {}
            offset = self.file.tell()
            for name, (spec, length, checksum) in entries.items():
                self.directory[name] = (offset, length, checksum, spec)
                offset += length
            if offset != self.file.seek(0, 2):
                raise ValueError("Incorrect archive length")
        except BaseException:
            self.close()
            raise

    def column(self, name):
        if self.file.closed:
            raise ValueError("Closed archive")
        if name not in self.cache:
            offset, length, digest, spec = self.directory[name]
            self.file.seek(offset)
            blob = self.file.read(length)
            if sha256(blob).hexdigest() != digest:
                raise ValueError(f"Corrupt field {name}")
            self.cache[name] = Field(spec, zstd.ZstdDecompressor().decompress(blob))
        return self.cache[name]

    def _scope(self, t, scope):
        result = {}
        for k in self.directory:
            if k.startswith(scope + "."):
                val = self.column(k).value(t)
                if val is not MISSING:
                    result[k[len(scope) + 1 :]] = val
        return result

    def log(self, t):
        if "logs" in self.directory:
            return self.column("logs").value(t)
        return [self._scope(t, "event")]

    def recall(self, t):
        if not 0 <= t < self.size:
            raise IndexError(t)
        return [self._scope(t, "state"), self.log(t)]

    def close(self):
        self.file.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class ColumnReader(Reader):
    """Match a named event field exactly, without searching unrelated log values."""

    def __init__(self, archive, marker="event.milestone"):
        super().__init__(archive)
        self.paths = set(archive.paths)
        self.indexed = archive.size
        self.marker = marker
        self.codes = None

    def refresh(self):
        pass

    def matches(self, terms, which):
        target = " ".join(terms).casefold()
        if self.marker in self.game.directory:
            column = self.game.column(self.marker)
            if column.kind == "dict":
                if self.codes is None:
                    self.codes = {}
                    for i, encoded in enumerate(column.param):
                        value = json.loads(encoded) if encoded else None
                        if isinstance(value, str):
                            self.codes.setdefault(value.casefold(), []).append(i)
                codes = self.codes.get(target, ())
                if not codes:
                    return []
                if len(codes) == 1:
                    code = codes[0]
                    first = (
                        column.raw.rfind(code)
                        if which == "last"
                        else column.raw.find(code)
                    )
                    if first < 0:
                        return []
                    result = [(first, 0)]
                    if which in ("second", "unique"):
                        second = column.raw.find(code, first + 1)
                        if second >= 0:
                            result.append((second, 0))
                    return result
        key = self.marker.split(".", 1)[1]
        turns = range(self.indexed)
        reverse = which == "last"
        hits = []
        for t in reversed(turns) if reverse else turns:
            events = self.game.log(t)
            indices = range(len(events))
            for i in reversed(indices) if reverse else indices:
                e = events[i]
                if (
                    isinstance(e, dict)
                    and isinstance(e.get(key), str)
                    and e[key].casefold() == target
                ):
                    hits.append((t, i))
                    if len(hits) == 2 or which in ("first", "last"):
                        return hits
        return hits

    def resolve(self, turn, path, anchor, event_id):
        if path in self.game.directory:
            value = self.game.column(path).value(turn)
            if value is MISSING:
                return Answer("unknown")
            return Answer("ok", turn, path, value, anchor, event_id)
        return super().resolve(turn, path, anchor, event_id)
