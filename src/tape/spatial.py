"""Independent blocks of time-by-field bit planes for exact JSON histories."""

import json
from hashlib import sha256
from pathlib import Path
from struct import Struct

import numpy as np
import zstandard as zstd

from .campaign import dump
from .compact import compress_events, restore_events
from .transitions import encode_transitions, expand_transitions, read_metadata
from .vt_native import LiveEncoder, vt_decode_y10

HEADER = Struct("<4sBBHIII32s")
LAYOUTS = (
    "tick",
    "stripe",
    "group",
    "tile",
    "delta",
    "fold",
    "changes",
    "page",
    "reel",
    "timeline",
)
TRANSITION_LAYOUTS = ("changes", "page", "reel", "timeline")
CODECS = ("hevc", "zstd", "xor")
MAX_BITS = 1024
MAX_META = 64 << 20


def _group(slots):
    """Greedily put fields changing on the same ticks next to one another."""
    changes = np.packbits(slots[1:] != slots[:-1], axis=0)
    masks = [int.from_bytes(col.tobytes(), "little") for col in changes.T]
    remaining = {i for i, v in enumerate(masks) if v}
    order = []
    while remaining:
        prev = masks[order[-1]] if order else 0
        k = max(
            remaining,
            key=lambda i: ((masks[i] & prev).bit_count(), masks[i].bit_count(), -i),
        )
        order.append(k)
        remaining.remove(k)
    return order + [i for i, v in enumerate(masks) if not v]


def _columns(rows, group):
    names = sorted({key for state, _ in rows for key in state})
    if len(names) * len(rows) > 16_777_216:
        raise ValueError("Too many state slots")
    tables = [{} for _ in names]
    slots = np.empty((len(rows), len(names)), dtype="<u2")
    # Repeated scalars need no JSON conversion. Distinguish true from 1 and
    # reserialize floats so negative zero retains its sign.
    missing = object()
    for j, key in enumerate(names):
        table = tables[j]
        previous = missing
        code = 0
        for i, (state, _) in enumerate(rows):
            value = state.get(key, missing)
            if not i or not (
                value is previous
                or (
                    type(value) in (int, str)
                    and type(value) is type(previous)
                    and value == previous
                )
            ):
                token = "" if value is missing else dump(value)
                code = table.setdefault(token, len(table))
                previous = value
            slots[i, j] = code
    if group:
        if sum(len(t) > 1 for t in tables) > MAX_BITS:
            raise ValueError("Too many changing fields")
        order = _group(slots)
        names = [names[j] for j in order]
        tables = [tables[j] for j in order]
        slots = np.ascontiguousarray(slots[:, order])
    return {k: list(table) for k, table in zip(names, tables, strict=True)}, slots


def _planes(tables):
    widths = [(len(values) - 1).bit_length() for values in tables.values()]
    if sum(widths) > MAX_BITS:
        raise ValueError("Block exceeds the bit-plane budget")
    return np.array(
        [16 * i + j for i, w in enumerate(widths) for j in range(w)], dtype=np.intp
    )


def _dimensions(ticks, bits, layout):
    windows = (ticks + 63) // 64
    height = ((bits + 63) // 64) * 64
    if layout == "reel":
        # 12 bits distinguish every possible change pattern in 4,096 ticks.
        return 1, 768
    if layout == "page":
        return 1, ((windows * bits + 63) // 64) * 64
    if layout in ("fold", "changes"):
        # Fill unused rows with the next window's active planes.
        return (windows * bits + height - 1) // height, height
    # timeline keeps the same change-code bit on each row across windows.
    return windows, height


def _pixels(slots, planes, layout):
    # Each 64-turn window produces one 64-pixel-wide frame.
    if layout in ("delta", "fold"):
        slots = slots.copy()
        slots[1:] ^= slots[:-1]
    n = (len(slots) + 63) // 64
    count, h = _dimensions(len(slots), len(planes), layout)
    raster = np.zeros((n * 64, ((len(planes) + 63) // 64) * 64), np.uint8)
    raster[: len(slots), : len(planes)] = np.unpackbits(
        slots.view(np.uint8), axis=1, bitorder="little"
    )[:, planes]
    raster = raster.reshape(n, 64, -1)
    if layout == "tick":
        return raster.reshape(n, h, 64)
    raster = raster.transpose(0, 2, 1)
    if layout in ("fold", "changes", "page", "reel"):
        packed = np.zeros((count * h, 64), np.uint8)
        packed[: n * len(planes)] = raster[:, : len(planes)].reshape(-1, 64)
        return packed.reshape(count, h, 64)
    if layout == "tile":
        # One 8x8 tile per bit, arranged in rows of eight tiles.
        raster = raster.reshape(n, h // 8, 8, 8, 8).transpose(0, 1, 3, 2, 4)
    return np.ascontiguousarray(raster.reshape(n, h, 64))


def _slots(pixels, planes, layout, shape):
    n, h, _ = pixels.shape
    if layout == "tile":
        pixels = (
            pixels.reshape(n, h // 8, 8, 8, 8)
            .transpose(0, 1, 3, 2, 4)
            .reshape(n, h, 64)
        )
    if layout in ("fold", "changes", "page", "reel"):
        n = (shape[0] + 63) // 64
        h = len(planes)
        pixels = pixels.reshape(-1, 64)[: n * h].reshape(n, h, 64)
    if layout != "tick":
        pixels = pixels.transpose(0, 2, 1)
    bits = np.zeros((shape[0], shape[1] * 16), np.uint8)
    bits[:, planes] = pixels.reshape(n * 64, h)[: shape[0], : len(planes)]
    slots = np.packbits(bits, axis=1, bitorder="little").view("<u2")
    if layout in ("delta", "fold"):
        return np.bitwise_xor.accumulate(slots, axis=0)
    return slots


def _decode_video(video, n, h):
    decoded = vt_decode_y10(video, width=64, height=h, expected_frames=n)
    return np.packbits(decoded >= 512, axis=2)


def _unzip(data, limit):
    if not 0 <= zstd.frame_content_size(data) <= limit:
        raise ValueError("Invalid compressed block size")
    return zstd.ZstdDecompressor().decompress(data)


class SpatialEncoder:
    """Reuse a hardware session while the frame height stays constant."""

    def __init__(self, codec="hevc", layout="group", quality=65, amplitude=384):
        if codec not in CODECS or layout not in LAYOUTS or not 1 <= quality <= 100:
            raise ValueError("Invalid codec, layout or quality")
        if type(amplitude) is not int or not 1 <= amplitude <= 511:
            raise ValueError("Invalid signal amplitude")
        self.amplitude = amplitude
        self.layout, self.codec, self.quality = layout, codec, quality
        self.encoder = None
        self.compressor = zstd.ZstdCompressor(level=9)

    def encode(self, rows):
        if not 1 <= len(rows) <= 4096:
            raise ValueError("Expected 1..4096 ticks")
        tables, slots = _columns(rows, self.layout not in ("tick", "stripe"))
        if self.layout in TRANSITION_LAYOUTS:
            metadata, slots, count = encode_transitions(rows, tables, slots)
            planes = np.arange((count - 1).bit_length())
        else:
            planes = _planes(tables)
            metadata = dump([tables, compress_events(rows)]).encode()
        return self._encode_block(metadata, slots, planes)

    def _encode_block(self, metadata, slots, planes):
        if len(metadata) > MAX_META:
            raise ValueError("Oversized dictionary and event log")
        meta = self.compressor.compress(metadata)
        video = side = b""
        if len(planes):
            if self.codec == "xor":
                diff = slots.copy()
                diff[1:] ^= slots[:-1]
                side = self.compressor.compress(diff)
            else:
                pixels = _pixels(slots, planes, self.layout)
                packed = np.packbits(pixels, axis=2)
                if self.codec == "zstd":
                    side = self.compressor.compress(packed)
                else:
                    n, h, w = pixels.shape
                    if self.encoder is None or self.encoder.height != h:
                        self.close()
                        self.encoder = LiveEncoder(w, h, self.quality)
                    frames = np.full((n, h * 3 // 2, w), 512, np.uint16)
                    frames[:, :h] = pixels.astype(np.uint16) * (2 * self.amplitude) + (
                        512 - self.amplitude
                    )
                    video = self.encoder.encode(frames)
                    fixes = packed ^ _decode_video(video, n, h)
                    if fixes.any():
                        side = self.compressor.compress(fixes)
        digest = sha256(metadata)
        digest.update(slots.tobytes())
        header = HEADER.pack(
            b"TSP1",
            CODECS.index(self.codec),
            LAYOUTS.index(self.layout),
            len(slots),
            len(meta),
            len(video),
            len(side),
            digest.digest(),
        )
        payload = header + meta + video + side
        return sha256(payload).digest() + payload

    def close(self):
        if self.encoder:
            self.encoder.close()
            self.encoder = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class SpatialBlock:
    """Verify a single block and address ticks without expanding nested state."""

    @staticmethod
    def _header(data):
        if len(data) < 32 + HEADER.size or sha256(data[32:]).digest() != data[:32]:
            raise ValueError("Damaged block")
        magic, c, l, n, m, v, s, checksum = HEADER.unpack_from(data, 32)
        pos = 32 + HEADER.size
        if (
            magic != b"TSP1"
            or c >= len(CODECS)
            or l >= len(LAYOUTS)
            or not 1 <= n <= 4096
            or pos + m + v + s != len(data)
        ):
            raise ValueError("Invalid block header")
        return c, l, n, m, v, s, checksum

    @classmethod
    def page_video(cls, data):
        """Extract a verified independent 64x64 page for batched decoding."""
        # The regular block reader verifies non-video blocks before use.
        if len(data) >= 32 + HEADER.size and HEADER.unpack_from(data, 32)[5] == 0:
            return None
        c, l, n, m, v, _, _ = cls._header(data)
        # A page can have at most n change patterns. The resulting upper
        # bound on height avoids inflating the dictionary here.
        if (
            v
            and CODECS[c] == "hevc"
            and LAYOUTS[l] == "page"
            and _dimensions(n, (n - 1).bit_length(), "page") == (1, 64)
        ):
            start = 32 + HEADER.size + m
            return data[start : start + v]
        return None

    @staticmethod
    def decode_pages(videos):
        return _decode_video(b"".join(videos), len(videos), 64)

    def __init__(self, data, *, _page=None):
        c, l, n, m, v, s, checksum = self._header(data)
        pos = 32 + HEADER.size
        self.codec, self.layout = CODECS[c], LAYOUTS[l]
        self.video_bytes = v
        self.repair_bytes = s if self.codec == "hevc" else 0
        raw = _unzip(data[pos : pos + m], MAX_META)
        if self.layout in TRANSITION_LAYOUTS:
            transition_spec = read_metadata(raw)
            count = len(transition_spec[2])
            if not 1 <= count <= n:
                raise ValueError("Invalid pattern count")
            planes = np.arange((count - 1).bit_length())
            shape = n, 1
        else:
            self.tables, spec = json.loads(raw)
            self.logs = restore_events(spec)
            if (
                len(self.logs) != n
                or len(self.tables) * n > 16_777_216
                or any(not a for a in self.tables.values())
            ):
                raise ValueError("Invalid block metadata")
            planes = _planes(self.tables)
            shape = n, len(self.tables)
        side = data[pos + m + v :]
        if not len(planes):
            self.slots = np.zeros(shape, dtype="<u2")
        elif self.codec == "xor":
            diff = np.frombuffer(_unzip(side, n * shape[1] * 2), "<u2").reshape(shape)
            self.slots = np.bitwise_xor.accumulate(diff, axis=0)
        else:
            frames, h = _dimensions(n, len(planes), self.layout)
            packed_shape = frames, h, 8
            if self.codec == "hevc":
                if _page is None:
                    packed = _decode_video(data[pos + m : pos + m + v], frames, h)
                else:
                    if _page.shape != packed_shape:
                        raise ValueError("Incorrect decoded page shape")
                    packed = _page
                if s:
                    packed ^= np.frombuffer(
                        _unzip(side, packed.size), np.uint8
                    ).reshape(packed_shape)
            else:
                packed = np.frombuffer(_unzip(side, frames * h * 8), np.uint8).reshape(
                    packed_shape
                )
            self.slots = _slots(
                np.unpackbits(packed, axis=2), planes, self.layout, shape
            )
        digest = sha256(raw)
        digest.update(self.slots.tobytes())
        if digest.digest() != checksum:
            raise ValueError("Reconstructed slots failed verification")
        if self.layout in TRANSITION_LAYOUTS:
            self.tables, self.logs, self.slots = expand_transitions(
                transition_spec, self.slots
            )

    def verify(self, rows):
        """Compare every snapshot, parsing a field only when its code changes."""
        if len(rows) != len(self.logs):
            raise ValueError("Unexpected row count")
        state = {}
        names = list(self.tables)
        changed = np.ones(self.slots.shape, dtype=bool)
        changed[1:] = self.slots[1:] != self.slots[:-1]
        ticks, fields = np.nonzero(changed)
        pos = 0
        for i, (expected, events) in enumerate(rows):
            while pos < len(ticks) and ticks[pos] == i:
                j = fields[pos]
                name = names[j]
                token = self.tables[name][self.slots[i, j]]
                if token:
                    state[name] = json.loads(token)
                else:
                    state.pop(name, None)
                pos += 1
            if state != expected or self.logs[i] != events:
                raise ValueError("State or event changed")

    def recall(self, tick):
        if type(tick) is not int or not 0 <= tick < len(self.logs):
            raise IndexError(tick)
        state = {}
        for (key, table), code in zip(
            self.tables.items(), self.slots[tick], strict=True
        ):
            if token := table[code]:
                state[key] = json.loads(token)
        return [state, json.loads(dump(self.logs[tick]))]


# Concatenated, independently verifiable blocks with a trailing seek index.
# Offsets and hashes bind each block to its place in the timeline.
ENTRY = Struct("<Q32s")
FOOTER = Struct("<4sQH")


def write_history(path, rows, *, interval=1024, **options):
    """Consume JSON snapshots in one pass. Atomically publish after verifying every block."""
    from itertools import islice

    if type(interval) is not int or not 1 <= interval <= 4096:
        raise ValueError("Invalid interval")

    def snapshots():
        for state, events in rows:
            if not isinstance(state, dict) or not isinstance(events, list):
                raise TypeError("Expected state object and ordered event list")
            row = [state, events]
            copy = json.loads(dump(row))
            if copy != row:
                raise ValueError("Use JSON values and string keys")
            yield copy

    def blocks(encoder):
        source = snapshots()
        while part := list(islice(source, interval)):
            payload = encoder.encode(part)
            SpatialBlock(payload).verify(part)
            yield len(part), payload

    with SpatialEncoder(**options) as encoder:
        _write_indexed(path, blocks(encoder), interval)


def _write_indexed(path, blocks, interval):
    from tempfile import NamedTemporaryFile

    path = Path(path)
    tmp = None
    index = bytearray()
    count = 0
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            for length, payload in blocks:
                index.extend(ENTRY.pack(f.tell(), payload[:32]))
                f.write(payload)
                count += length
            if not count:
                raise ValueError("Empty history")
            footer = FOOTER.pack(b"TSI1", count, interval)
            f.write(index)
            f.write(footer)
            f.write(sha256(index + footer).digest())
        tmp.replace(path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


class SpatialHistory:
    """Seek an indexed history with a one-block cache."""

    def __init__(self, path):
        self.file = Path(path).open("rb")  # noqa: SIM115 - owned until close or context exit
        self.loaded = None
        self.block = None
        self.blocks_read = 0
        try:
            f = self.file
            end = f.seek(0, 2) - FOOTER.size - 32
            if end < ENTRY.size:
                raise ValueError("Truncated history")
            f.seek(end)
            footer = f.read(FOOTER.size)
            magic, self.count, self.interval = FOOTER.unpack(footer)
            digest = f.read(32)
            if magic != b"TSI1" or not self.count or not 1 <= self.interval <= 4096:
                raise ValueError("Invalid history footer")
            n = (self.count + self.interval - 1) // self.interval
            self.index_start = end - n * ENTRY.size
            if self.index_start < 0:
                raise ValueError("Index too large")
            f.seek(self.index_start)
            index = f.read(n * ENTRY.size)
            if sha256(index + footer).digest() != digest:
                raise ValueError("Index verification failed")
            self.entries = list(ENTRY.iter_unpack(index))
            if self.entries[0][0] != 0:
                raise ValueError("Invalid first offset")
            self.entries.append((self.index_start, None))
            if any(
                self.entries[i + 1][0] - self.entries[i][0] < 32 + HEADER.size
                for i in range(n)
            ):
                raise ValueError("Invalid block length")
        except BaseException:
            self.close()
            raise

    def __len__(self):
        return self.count

    def recall(self, tick):
        start, block = self._change_block(tick)
        return block.recall(tick - start)

    def _change_block(self, tick):
        if type(tick) is not int or not 0 <= tick < self.count:
            raise IndexError(tick)
        if self.file.closed:
            raise ValueError("Closed history")
        b = tick // self.interval
        if b != self.loaded:
            offset, digest = self.entries[b]
            self.file.seek(offset)
            blob = self.file.read(self.entries[b + 1][0] - offset)
            if blob[:32] != digest:
                raise ValueError("Block out of order")
            block = SpatialBlock(blob)
            if len(block.logs) != min(self.interval, self.count - b * self.interval):
                raise ValueError("Unexpected block size")
            self.block = block
            self.loaded = b
            self.blocks_read += 1
        return b * self.interval, self.block

    def close(self):
        self.file.close()
        self.block = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
