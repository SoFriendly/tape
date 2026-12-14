"""Column dictionaries for game state, bit-packed into HEVC. Events stay verbatim."""
import json
import struct
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import zstandard as zstd

from .vt_native import vt_decode_y10, vt_encode_y10

# JSONEncoder creates fresh per-call state for circular reference detection.
dump = json.JSONEncoder(separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode


def _changes(stream, count):
    frames = vt_decode_y10(stream, expected_frames=count, height=64, width=64)
    return frames >= 64


def checked_row(state, events):
    """Return both the isolated JSON values and their original serialization."""
    if not isinstance(state, dict) or not isinstance(events, list):
        raise TypeError("Expected a state object and event list")
    row = [state, events]
    data = dump(row)
    copy = json.loads(data)
    if copy != row:
        raise ValueError("Use JSON types and string keys")
    return copy, data


class Campaign:
    def __init__(self):
        self.rows = []

    def record(self, state, events):
        """Append one complete JSON object and its ordered list of events."""
        copy, _ = checked_row(state, events)
        self.rows.append(copy)

    def recall(self, turn):
        if not 0 <= turn < len(self.rows):
            raise IndexError(turn)
        return json.loads(dump(self.rows[turn]))

    def encode(self):
        if not self.rows:
            raise ValueError("No turns recorded")
        names = dict.fromkeys(k for state, _ in self.rows for k in state)
        # A column stores the initial value followed by new values in order.
        # Video records the exact turn at which each new value takes effect.
        columns, tables = [], {}
        for key in names:
            changes = np.zeros(len(self.rows), dtype=bool)
            values = []
            for i, (state, _) in enumerate(self.rows):
                value = dump(state[key]) if key in state else ''
                if not values or value != values[-1]:
                    values.append(value)
                    changes[i] = i != 0
            tables[key] = values
            if len(values) > 1:
                columns.append(changes)
        n = len(self.rows)
        count = max(1, (len(columns)*n+4095)//4096)
        bits = np.zeros((count, 64, 64), dtype=bool)
        if columns:
            bits.ravel()[:len(columns)*n] = np.asarray(columns).ravel()
        stream = vt_encode_y10(bits.astype(np.uint16)*128, quality=65)
        fixes = np.flatnonzero(bits != _changes(stream, count)).tolist()
        meta = dump([tables, [e for _, e in self.rows], count, fixes]).encode()
        header = zstd.ZstdCompressor(level=9).compress(meta)
        payload = struct.pack('<I', len(header)) + header + stream
        return b'TDM2' + sha256(payload).digest() + sha256(bits).digest() + payload

    @classmethod
    def decode(cls, data):
        if data[:4] != b'TDM2' or sha256(data[68:]).digest() != data[4:36]:
            raise ValueError("Campaign integrity check failed")
        offset = 72 + struct.unpack_from('<I', data, 68)[0]
        tables, events, count, fixes = json.loads(zstd.ZstdDecompressor().decompress(data[72:offset]))
        bits = _changes(data[offset:], count)
        bits.ravel()[fixes] ^= True
        if sha256(bits).digest() != data[36:68]:
            raise ValueError("State bit verification failed")
        offset = 0
        result = cls()
        result.rows = [[{}, e] for e in events]
        for key, table in tables.items():
            if len(table) == 1:
                if table[0]:
                    value = json.loads(table[0])
                    for state, _ in result.rows:
                        state[key] = value
                continue
            ids = bits.ravel()[offset:offset+len(events)].cumsum()
            offset += len(events)
            values = [json.loads(v) if v else None for v in table]
            for (state, _), idx in zip(result.rows, ids):
                if table[idx]:
                    state[key] = values[idx]
        return result

    def save(self, path):
        data = self.encode()
        if self.decode(data).rows != self.rows:
            raise ValueError("Campaign verification failed")
        with NamedTemporaryFile(dir=Path(path).parent, delete=False) as file:
            file.write(data)
        Path(file.name).replace(path)

    @classmethod
    def load(cls, path):
        return cls.decode(Path(path).read_bytes())
