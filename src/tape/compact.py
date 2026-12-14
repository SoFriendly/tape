"""Experimental TDM3 storage for repeated change patterns and uniform event schemas."""

import json
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack_from
from tempfile import NamedTemporaryFile

import numpy as np
import zstandard as zstd

from .campaign import Campaign, dump
from .patterns import expand_changes, pack_changes
from .vt_native import vt_decode_y10, vt_encode_y10


def compress_events(rows):
    # Use columns when every event has the same schema. Keep arbitrary JSON otherwise.
    events = [log for _, log in rows]
    if not all(len(log) == 1 and isinstance(log[0], dict) for log in events):
        return [None, events]
    keys = list(events[0][0])
    if not keys or not all(list(log[0]) == keys for log in events):
        return [None, events]
    return [keys, [[log[0][k] for log in events] for k in keys]]


def restore_events(spec):
    keys, values = spec
    if keys is None:
        return values
    return [[dict(zip(keys, row, strict=True))] for row in zip(*values, strict=True)]


def read_video(stream, count):
    return vt_decode_y10(stream, expected_frames=count, width=64, height=64) >= 64


class Compact(Campaign):
    magic = b"TDM3"

    def _pack(self, bits):
        stream = vt_encode_y10(bits.astype(np.uint16) * 128, quality=65)
        fixes = np.flatnonzero(bits != read_video(stream, len(bits))).tolist()
        return stream, fixes

    _unpack = staticmethod(read_video)

    def encode(self):
        if not self.rows:
            raise ValueError("No turns recorded")
        keys = dict.fromkeys(k for state, _ in self.rows for k in state)
        missing = object()
        tables, columns = {}, []
        for k in keys:
            previous = missing
            values = []
            mask = np.zeros(len(self.rows), dtype=bool)
            for i, (state, _) in enumerate(self.rows):
                v = state.get(k, missing)
                if i and (
                    v is previous
                    or (
                        type(v) in (int, bool, str)
                        and type(v) is type(previous)
                        and v == previous
                    )
                ):
                    continue
                previous = v
                s = dump(v) if v is not missing else ""
                if not values or s != values[-1]:
                    mask[i] = i != 0
                    values.append(s)
            if len(values) > 1:
                columns.append(mask)
            tables[k] = values
        matrix = np.asarray(columns, dtype=bool).reshape(len(columns), len(self.rows))
        flat, indices = pack_changes(matrix)
        count = max(1, (flat.size + 4095) // 4096)
        bits = np.zeros((count, 64, 64), dtype=bool)
        bits.ravel()[: flat.size] = flat
        stream, fixes = self._pack(bits)
        meta = dump([tables, compress_events(self.rows), count, fixes]).encode()
        header = zstd.ZstdCompressor(level=9).compress(
            pack("<I", len(indices)) + indices + meta
        )
        payload = pack("<I", len(header)) + header + stream
        return self.magic + sha256(payload).digest() + sha256(bits).digest() + payload

    @classmethod
    def timeline(cls, data):
        if data[:4] != cls.magic or sha256(data[68:]).digest() != data[4:36]:
            raise ValueError("Corrupt archive")
        start = 72 + unpack_from("<I", data, 68)[0]
        meta = zstd.ZstdDecompressor().decompress(data[72:start])
        end = 4 + unpack_from("<I", meta)[0]
        tables, spec, count, fixes = json.loads(meta[end:])
        bits = cls._unpack(data[start:], count)
        bits.ravel()[fixes] ^= True
        if sha256(bits).digest() != data[36:68]:
            raise ValueError("Change matrix checksum mismatch")
        fields = sum(len(vals) > 1 for vals in tables.values())
        size = len(spec[1]) if spec[0] is None else len(spec[1][0])
        masks = expand_changes(bits.ravel(), meta[4:end], fields, size)
        return Timeline(tables, spec, masks, size)

    @classmethod
    def decode(cls, data):
        timeline = cls.timeline(data)
        tables = timeline.tables
        events = restore_events(timeline.spec)
        masks = iter(timeline.masks)
        patches = {}
        for k, values in tables.items():
            turns = [0]
            if len(values) > 1:
                turns.extend(np.flatnonzero(next(masks)).tolist())
            for t, v in zip(turns, values, strict=True):
                patches.setdefault(t, []).append((k, v))
        result = cls()
        state = {}
        for t, log in enumerate(events):
            for k, v in patches.get(t, ()):
                if v:
                    state[k] = json.loads(v)
                else:
                    state.pop(k, None)
            result.rows.append([state.copy(), log])
        return result

    def save(self, path):
        data = self.encode()
        if self.decode(data).rows != self.rows:
            raise ValueError("State changed")
        with NamedTemporaryFile(dir=Path(path).parent, delete=False) as f:
            f.write(data)
        Path(f.name).replace(path)

    @classmethod
    def load(cls, path):
        return cls.decode(Path(path).read_bytes())


class Packed(Compact):
    """Matched control using bit packing and zstd instead of HEVC."""

    magic = b"TDP3"

    def _pack(self, bits):
        return zstd.ZstdCompressor(level=9).compress(np.packbits(bits).tobytes()), []

    @staticmethod
    def _unpack(data, count):
        raw = zstd.ZstdDecompressor().decompress(data)
        return (
            np.unpackbits(np.frombuffer(raw, dtype=np.uint8))
            .astype(bool)
            .reshape(count, 64, 64)
        )


class Timeline:
    """Read verified column data directly without expanding every snapshot."""

    def __init__(self, tables, spec, masks, size):
        self.tables = tables
        self.spec = spec
        self.size = size
        self.masks = masks
        self.changes = {}
        columns = iter(masks)
        for field, values in tables.items():
            if len(values) > 1:
                turns = np.flatnonzero(next(columns))
                if len(turns) != len(values) - 1 or turns[0] == 0:
                    raise ValueError("Inconsistent field changes")
                self.changes[field] = turns

    def log(self, turn):
        keys, values = self.spec
        if keys is None:
            return values[turn]
        return [{k: col[turn] for k, col in zip(keys, values, strict=True)}]

    def recall(self, turn):
        if not 0 <= turn < self.size:
            raise IndexError(turn)
        state = {}
        for key, values in self.tables.items():
            index = 0
            if key in self.changes:
                index = self.changes[key].searchsorted(turn, side="right")
            if values[index]:
                state[key] = json.loads(values[index])
        return state, json.loads(dump(self.log(turn)))
