"""Standalone Annex B HEVC. Every turn, event and check lives in the luma plane."""

import ctypes
import json
import mmap
import os
import re
import secrets
import sys
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import cache, lru_cache
from hashlib import sha256
from itertools import islice
from pathlib import Path
from struct import Struct
from tempfile import NamedTemporaryFile

import numpy as np
import zstandard as zstd

from . import video_chat, video_columns
from .campaign import checked_row
from .video_events import GROUP, EventDirectory
from .vt_native import LiveEncoder, vt_decode_grid, vt_decode_y10

_VPS = b"\0\0\0\1\x40\x01"
# Annex B access unit delimiter for an intra picture with unchanged parameters.
_AUD = b"\0\0\0\1\x46\x01\x10"
_BOUNDARY = re.compile(re.escape(_VPS) + b"|" + re.escape(_AUD))
_HEADER = Struct("<4sQBB16s")
CAPACITY = 63 * 64
# Reserve one of the 32 hardware submission slots for the previous tail.
MAX_BATCH_GROUPS = 31
_LEARN_AT = 3 * GROUP
# A wide group holds up to 1 MiB of original JSON plus a separate directory.
WIDE_LIMIT = 1 << 20
_WIDE = Struct("<cII")
_ENTRY = Struct("<I32s")
_MAX_PICTURES = 1 + (WIDE_LIMIT + 65535 + _WIDE.size + CAPACITY - 1) // CAPACITY
_MAX_PACKET = 4 << 20
# Crossover measured on one APFS volume. Other storage may differ.
_CLONE_MIN = 1 << 20


def _digest(header, body, base):
    check = sha256(header + body.tobytes())
    if base:
        check.update(b"\0".join(base))
    return check.digest()


class _WideRows(list):
    """Self-contained rows, never a shared dictionary for later groups."""

    event_directory = None


def _wide_layout(payload, kind):
    # Preserve motion prediction for repeating text. Sample up to four
    # picture bodies to keep selection cost bounded even for a 1 MiB group.
    if len(payload) > CAPACITY:
        sample = memoryview(payload)
        starts = range(0, len(payload) - CAPACITY + 1, max(CAPACITY, len(payload) // 4))
        for i in starts:
            words = sample[i : i + CAPACITY].cast("Q")
            if len(set(words)) * 2 < len(words):
                return b"TVM4"
    if kind == b"R" and len(payload) > 4 * CAPACITY:
        return b"TVM6"
    return b"TVM5"


_PAGE_LIMIT = 65536


def _expand_page(frame):
    try:
        if not CAPACITY < zstd.frame_content_size(frame) <= _PAGE_LIMIT:
            raise ValueError("Invalid compressed column size")
        return zstd.ZstdDecompressor().decompress(frame, allow_extra_data=False)
    except zstd.ZstdError as exc:
        raise ValueError("Invalid compressed column frame") from exc


def _compress_page(payload):
    """Only switch layouts for a substantial saving and a single data picture."""
    if not CAPACITY < len(payload) <= _PAGE_LIMIT:
        return None
    frame = zstd.ZstdCompressor(level=3, write_checksum=True).compress(payload)
    if len(frame) + _WIDE.size > CAPACITY or len(frame) * 5 > len(payload) * 3:
        return None
    if _expand_page(frame) != payload:
        raise ValueError("Compressed column transform changed memory")
    return frame


def _wide_pixels(stream, start, rows, final, columns, directory, *, chat=None):
    raw = b"\0".join(rows)
    if len(raw) > WIDE_LIMIT:
        raise ValueError(f"Video group at turn {start} exceeds {WIDE_LIMIT} bytes")
    kind, payload = b"R", raw
    if chat is not None:
        kind, payload = b"T", chat
    elif columns:
        packed = video_columns.pack(rows, len(raw))
        if packed is not None:
            page = video_columns.Page(packed, len(rows))
            if list(page) != rows:
                raise ValueError("Column transform changed memory")
            kind, payload = b"C", packed[: page.used]
    index = b""
    if final and directory is not None:
        candidate = directory.encode(65535)
        if len(candidate) <= 65535:
            index = candidate
    frame = _compress_page(payload) if kind == b"C" else None
    if frame is not None:
        kind, payload = b"Z", frame
    layout = _wide_layout(payload, kind)
    if kind in (b"Z", b"T"):
        # Keep the filter prefix aligned when the directory needs more pictures.
        data = _WIDE.pack(kind, len(payload), len(index)) + payload
        if len(data) + len(index) > CAPACITY:
            data = data.ljust(CAPACITY, b"\0")
        data += index
    elif layout == b"TVM6":
        # The first picture checks the length and SHA-256 of each
        # row and of the optional event directory. Raw rows need no separator.
        entries = b"".join(
            _ENTRY.pack(len(r), sha256(r).digest()) for r in (*rows, index)
        )
        data = entries.ljust(CAPACITY, b"\0") + b"".join(rows) + index
    else:
        if (
            layout == b"TVM5"
            and kind == b"C"
            and len(index) >= CAPACITY
            and index.startswith(b"QF1")
        ):
            # Zero padding is legal inside column pages. Start the growing
            # directory on a picture boundary so old filters keep their pixels.
            padding = -(_WIDE.size + len(payload)) % CAPACITY
            if len(payload) + padding <= WIDE_LIMIT:
                payload += bytes(padding)
        data = _WIDE.pack(kind, len(payload), len(index)) + payload + index
    count = (len(data) + CAPACITY - 1) // CAPACITY
    pixels = np.zeros((count, 64, 64), np.uint8)
    body = pixels[:, 1:].reshape(count, CAPACITY)
    body[:] = np.frombuffer(data.ljust(count * CAPACITY, b"\0"), np.uint8).reshape(
        count, CAPACITY
    )
    if layout == b"TVM6":
        body = body[:1]
    header = _HEADER.pack(layout, start, len(rows), final, stream)
    pixels[0, 0, : len(header) + 32] = np.frombuffer(
        header + _digest(header, body, ()), np.uint8
    )
    return pixels, (), kind in (b"Z", b"T") and count == 1


def _wide_rows(body, count, start, final):
    kind, size, nindex = _WIDE.unpack_from(body)
    end = _WIDE.size + size
    index_at = end
    if kind in (b"Z", b"T"):
        if end > CAPACITY:
            raise ValueError("Compressed page exceeds one picture")
        if end + nindex > CAPACITY:
            index_at = CAPACITY
    stop = index_at + nindex
    if (
        any(body[end:index_at])
        or not 0 < size <= WIDE_LIMIT
        or nindex > 65535
        or (nindex and not final)
        or stop > len(body)
        or len(body) - stop >= CAPACITY
        or any(body[stop:])
    ):
        raise ValueError("Invalid wide video lengths")
    payload = body[_WIDE.size : end]
    if kind == b"T":
        rows = _WideRows(video_chat.unpack(payload, count))
    elif kind == b"R":
        rows = _WideRows(payload.split(b"\0"))
    elif kind in (b"C", b"Z"):
        if kind == b"Z":
            payload = _expand_page(payload)
        rows = _WideRows(video_columns.Page(payload, count))
    else:
        raise ValueError("Unknown wide video encoding")
    if (
        len(rows) != count
        or not all(rows)
        or sum(map(len, rows)) + count - 1 > WIDE_LIMIT
    ):
        raise ValueError("Invalid wide video rows")
    if nindex:
        rows.event_directory = EventDirectory.decode(body[index_at:stop], start + count)
    return rows


def _prepare(
    stream,
    start,
    rows,
    final,
    columns,
    base,
    directory=None,
    expand=None,
    *,
    seed=(),
    learned=(),
    spill=True,
):
    if columns and not (base or seed or learned):
        chat = video_chat.pack(rows)
        if chat is not None and len(chat) + _WIDE.size <= CAPACITY:
            return _wide_pixels(
                stream, start, rows, final, columns, directory, chat=chat
            )
    if any(len(row) > CAPACITY for row in rows):
        return _wide_pixels(stream, start, rows, final, columns, directory)
    anchor = video_columns.pack_anchor(rows, CAPACITY, base, seed) if seed else None
    if anchor is not None:
        original_count = len(base)
        base = ()
        packed = anchor
    else:
        packed = (
            video_columns.pack(rows, CAPACITY, learned or base) if columns else None
        )
        if learned:
            if packed is None:
                # New local fragments can exhaust the 255 available IDs.
                # Try the smaller original dictionary before dropping sharing.
                learned = ()
                packed = video_columns.pack(rows, CAPACITY, base)
            else:
                base = learned
    if base and packed is None:
        base = ()
        packed = video_columns.pack(rows, CAPACITY)
    if spill and columns and packed is None:
        # Dialogue can overflow a single picture even when every individual
        # turn fits. Retry as a self-contained page spanning multiple pictures.
        return _wide_pixels(stream, start, rows, final, True, directory)
    table = ()
    if packed is not None:
        page = video_columns.Page(packed, len(rows), base, expand=expand)
        if start <= _LEARN_AT:
            table = tuple(page.table)
        if list(page) != rows:
            raise ValueError("Column transform changed memory")
        pixels = np.zeros((1, 64, 64), np.uint8)
        body = pixels[:, 1:].reshape(1, CAPACITY)
        if final and directory is not None:
            limit = (
                65535
                if directory.word_filters is not None
                else CAPACITY - page.used - 2
            )
            index = directory.encode(limit)
            size = len(index) + 2
            if size <= CAPACITY - page.used:
                packed = packed[:-size] + index + len(index).to_bytes(2, "little")
                final = 3
            elif spill and len(index) <= 65535:
                # The last partial page may fit without its action index.
                # Avoid forcing a full replay on the next cold lookup.
                return _wide_pixels(stream, start, rows, final, True, directory)
        body[0] = np.frombuffer(packed, np.uint8)
        magic = b"TVM3" if base else b"TVM2"
        if anchor is not None:
            magic = b"TVM7"
            # The first fragment always has a zero prefix. Its unused length
            # byte stores the size of the original dictionary within this one.
            body[0, 1] = original_count
        elif learned and base:
            magic = b"TVM8"
    else:
        pixels = np.zeros((len(rows), 64, 64), np.uint8)
        body = pixels[:, 1:].reshape(len(rows), CAPACITY)
        for i, raw in enumerate(rows):
            body[i, : len(raw)] = np.frombuffer(raw, np.uint8)
        magic = b"TVM1"
    header = _HEADER.pack(magic, start, len(rows), final, stream)
    digest = _digest(header, body, base)
    pixels[0, 0, : len(header) + 32] = np.frombuffer(header + digest, np.uint8)
    return pixels, table, packed is not None


def _tile_luma(pixels):
    """Place consecutive runs of 16 bytes in 4x4 blocks, with zero at 128."""
    blocks = pixels.reshape(-1, 16, 16, 4, 4)
    return blocks.transpose(0, 1, 3, 2, 4).reshape(pixels.shape) ^ 128


def _untile_luma(pixels):
    blocks = pixels.reshape(-1, 16, 4, 16, 4)
    return blocks.transpose(0, 1, 3, 2, 4).reshape(pixels.shape) ^ 128


def _split_luma(logical):
    """Use separate low and high planes when the second half is zero."""
    halves = logical[:, :32]
    planes = np.concatenate((halves & 15, halves >> 4), axis=1)
    return (_tile_luma(planes) ^ 136).astype(np.uint16) + 504


_BIT_SHIFTS = np.arange(7, dtype=np.uint8)


def _seven_luma(logical):
    """Store seven low bits per sample and group adjacent high bits in the tail."""
    source = logical[:, :56]
    high = source.reshape(-1, 512, 7) >> 7
    tail = np.bitwise_or.reduce(high << _BIT_SHIFTS, axis=2)
    planes = np.concatenate((source & 127, tail.reshape(-1, 8, 64)), axis=1)
    return (_tile_luma(planes) ^ 192).astype(np.uint16) + 448


def _unpack_seven(y):
    if y.min() < 448 or y.max() > 575:
        raise ValueError("Invalid seven-bit luma")
    logical = _untile_luma((y & 127).astype(np.uint8) ^ 128)
    tail = logical[:, 56:].reshape(-1, 512, 1)
    logical[:, :56] |= ((tail >> _BIT_SHIFTS) << 7).reshape(-1, 56, 64)
    logical[:, 56:] = 0
    return logical


def _compact(
    encoder,
    pending,
    *,
    tiled=True,
    tail=None,
    reuse=None,
    centered=False,
    nibbles=False,
):
    logical = np.stack(pending)
    pixels = _tile_luma(logical) if tiled else logical
    if centered or nibbles:
        if not tiled:
            raise ValueError("Centering requires compact tiled pictures")
        pixels = pixels.astype(np.uint16) + 384
        if nibbles:
            fits = ~logical[:, 32:].any(axis=(1, 2))
            if fits.any():
                pixels[fits] = _split_luma(logical[fits])
            medium = ~fits & ~logical[:, 56:].any(axis=(1, 2))
            if medium.any():
                pixels[medium] = _seven_luma(logical[medium])
    if tail is None:
        encode = encoder.encode_luma10 if centered or nibbles else encoder.encode_luma
        videos = encode(pixels)
    else:
        # A compressed final page with a directory can span several intra
        # pictures. Submit it beside the tiled pages, keeping packet boundaries.
        slices, parts = _intra(encoder, tail, reuse, prefix=pixels)
        videos = slices[: len(pending)] + [_join_pictures(slices[len(pending) :])]
        if len(videos[-1]) > _MAX_PACKET:
            raise ValueError("Oversized video group")
    if any(not v.startswith(_VPS) or v.count(_VPS) != 1 for v in videos):
        raise ValueError("Expected independent HEVC groups")
    recovered = vt_decode_y10(
        b"".join(videos),
        expected_frames=len(pending) + (0 if tail is None else len(tail)),
        width=64,
        height=64,
    )
    # Retain all ten bits until verification so a high-bit error cannot wrap.
    pages = recovered[: len(pending)]
    if nibbles:
        pages = np.concatenate([_normalize_luma(page[None]) for page in pages])
    elif centered:
        pages = pages - 384
    if tiled and not nibbles:
        pages = _untile_luma(pages)
    if not np.array_equal(logical, pages):
        raise ValueError("Non-exact compact video")
    if tail is not None:
        if not np.array_equal(tail, recovered[len(pending) :]):
            raise ValueError("Non-exact video tail")
        reuse.clear()
        for frame in tail:
            key = frame.tobytes()
            reuse[key] = parts[key]
    return videos


def _encode(
    encoder,
    stream,
    start,
    rows,
    final,
    columns,
    base=(),
    directory=None,
    reuse=None,
    expand=None,
):
    pixels, table, compact = _prepare(
        stream, start, rows, final, columns, base, directory, expand
    )
    if compact:
        if reuse:
            reuse.clear()
        return _compact(encoder, [pixels[0]])[0], table
    return _grid(encoder, pixels, start, reuse), table


def _intra(encoder, pixels, reuse, *, prefix=None):
    """Encode unique independent Main10 pictures and restore their order."""
    # Preserve byte keys for direct tail pictures across mixed-depth batches.
    keys = [frame.tobytes() for frame in pixels]
    if prefix is not None:
        keys = [frame.tobytes() for frame in prefix] + keys
        pixels = np.concatenate((prefix, pixels))
    encode = encoder.encode_luma10 if pixels.dtype == np.uint16 else encoder.encode_luma
    # Cache only this group's distinct pictures, keyed by every source byte.
    parts = {key: reuse[key] for key in keys if key in reuse}
    missing = {key: i for i, key in enumerate(keys) if key not in parts}
    todo = list(missing)
    for i in range(0, len(todo), 32):
        batch = todo[i : i + 32]
        encoded = encode(pixels[[missing[key] for key in batch]])
        parts.update(zip(batch, encoded, strict=True))
    return [parts[key] for key in keys], parts


def _join_pictures(packets):
    # One VPS marker per logical group, including groups larger than a
    # single encoder submission. Drop only identical parameter sets.
    first = packets[0]
    if len(packets) == 1:
        return first
    pps = first.index(b"\0\0\0\1\x44\x01")
    prefix = first[: first.index(b"\0\0\0\1", pps + 6)]
    if not prefix.startswith(_VPS) or any(
        not part.startswith(prefix) for part in packets
    ):
        raise ValueError("Changed HEVC parameters within a video group")
    return first + b"".join(part[len(prefix) :] for part in packets[1:])


def _grid(encoder, pixels, start, reuse=None):
    magic, _, _, final, _ = _HEADER.unpack_from(pixels[0, 0])
    direct = magic in (b"TVM5", b"TVM6")
    if direct:
        slices, parts = _intra(encoder, pixels, reuse or {})
        video = _join_pictures(slices)
    else:
        video = _join_pictures(
            [
                encoder.encode_grid(pixels[i : i + GROUP])
                for i in range(0, len(pixels), GROUP)
            ]
        )
    if len(video) > _MAX_PACKET:
        raise ValueError("Oversized video group")
    if not video.startswith(_VPS) or video.count(_VPS) != 1:
        raise ValueError("Expected one independent HEVC group")
    recovered = _pixels(video, len(pixels), direct=direct)
    if not np.array_equal(pixels, recovered):
        raise ValueError(f"Non-exact HEVC group at turn {start}")
    if reuse is not None:
        reuse.clear()
        if direct and final:
            reuse.update(parts)
    return video


def _batches(rows, columns, shared, batch_size):
    if type(batch_size) is not int or not 1 <= batch_size <= 32:
        raise ValueError("Expected 1 to 32 pictures per batch")
    pending = []
    # Snapshot on arrival even when the producer mutates and reuses a dict.
    it = (checked_row(state, events)[1].encode() for state, events in rows)
    batch = list(islice(it, GROUP + 1))
    if not batch:
        raise ValueError("Empty video history")
    stream = os.urandom(16)
    start = 0
    base = ()
    while batch:
        final = len(batch) <= GROUP
        pixels, table, compact = _prepare(
            stream, start, batch[:GROUP], final, columns or shared, base
        )
        if shared and not start:
            base = table
        if compact:
            pending.append(pixels[0])
            if final or len(pending) == batch_size:
                yield pending, None, final
                pending = []
        else:
            if pending:
                yield pending, None, False
                pending = []
            yield pixels, start, final
        if final:
            break
        start += GROUP
        batch = batch[GROUP:] + list(islice(it, GROUP))


def _encode_batch(encoder, pictures, grid_start):
    if grid_start is None:
        return _compact(encoder, pictures)
    return [_grid(encoder, pictures, grid_start)]


def packets(rows, *, columns=False, shared=False, batch_size=1, pipeline=False):
    """Yield verified HEVC groups. Pipelining reads ahead by one batch."""
    batches = _batches(rows, columns, shared, batch_size)
    with closing(LiveEncoder(64, 64, quality=100)) as encoder:
        if not pipeline:
            for pictures, grid_start, _ in batches:
                yield from _encode_batch(encoder, pictures, grid_start)
            return
        # Prepare on the caller's thread. One worker owns all hardware calls.
        # Always drain the worker before closing the underlying native session.
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = None
            for pictures, grid_start, final in batches:
                if job is None and final:
                    yield from _encode_batch(encoder, pictures, grid_start)
                    return
                previous = job.result() if job is not None else ()
                job = pool.submit(_encode_batch, encoder, pictures, grid_start)
                yield from previous
            if job is not None:
                yield from job.result()


def save_video(
    path, rows, *, columns=False, shared=False, batch_size=16, pipeline=True
):
    """Publish only after the hardware decoder reproduces every input pixel."""
    videos = packets(
        rows,
        columns=columns,
        shared=shared,
        batch_size=batch_size,
        pipeline=pipeline and (columns or shared),
    )
    with closing(videos):
        _write_packets(Path(path), videos)


def _write_packets(path, videos):
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.writelines(videos)
            f.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def _pixels(video, n, *, direct=False):
    if n == 1 or direct:
        y = vt_decode_y10(video, expected_frames=n, width=64, height=64)
        return _normalize_luma(y)
    return vt_decode_grid(video, expected_frames=n, width=64, height=64)


def _unpack_split(y):
    """Validate all ten bits before combining matching tiled low/high planes."""
    if y.min() < 504 or y.max() > 519:
        raise ValueError("Invalid four-bit luma")
    # The signed shift around 512 preserves each nibble in the bottom four
    # bits. Both halves use identical tile order, so undo that order once.
    packed = ((y[:, :32] & 15) | (y[:, 32:] << 4)).astype(np.uint8)
    logical = np.zeros(y.shape, dtype=np.uint8)
    blocks = packed.reshape(-1, 8, 4, 16, 4)
    logical[:, :32] = blocks.transpose(0, 1, 3, 2, 4).reshape(packed.shape)
    return logical


def _normalize_luma(y):
    # Compact tiles preserve the first four byte positions. Legacy direct
    # and scaled pictures start with T (84) and 4*T (336) respectively.
    if len(y) == 1 and y[0, 0, 0] == 468:
        return _unpack_seven(y)
    if len(y) == 1 and y[0, 0, 0] == 516:
        return _unpack_split(y)
    if len(y) == 1 and y[0, 0, 0] == (ord("T") ^ 128) + 384:
        if y.min() < 384 or y.max() > 639:
            raise ValueError("Invalid centered luma")
        return _untile_luma((y - 384).astype(np.uint8))
    if len(y) == 1 and y[0, 0, 0] == (ord("T") ^ 128):
        if y.max() > 255:
            raise ValueError("Invalid tiled luma")
        return _untile_luma(y.astype(np.uint8))
    if y[0, 0, 0] == ord("T"):
        if y.max() > 255:
            raise ValueError("Invalid column luma")
        return y.astype(np.uint8)
    return np.minimum((y + 2) // 4, 255).astype(np.uint8)


class _SeekRows:
    """TVM6 row spans. Decode missing pictures once and check every requested row."""

    event_directory = None

    def __init__(self, manifest, count, start, final, pictures, read):
        self.read = read
        self.cache = {}
        self.spans = []
        offset = 0
        for i in range(count + 1):
            length, digest = _ENTRY.unpack_from(manifest, i * _ENTRY.size)
            if i < count and not length:
                raise ValueError("Empty video row")
            self.spans.append((offset, offset + length, digest))
            offset += length
        total = self.spans[-1][0]
        if (
            total + count - 1 > WIDE_LIMIT
            or length > 65535
            or (length and not final)
            or (offset + CAPACITY - 1) // CAPACITY != pictures
            or any(manifest[(count + 1) * _ENTRY.size :])
        ):
            raise ValueError("Invalid video row directory")
        self.end = offset
        if length:
            self.event_directory = EventDirectory.decode(
                self._get(self.spans[-1]), start + count
            )
        elif digest != sha256(b"").digest():
            raise ValueError("Invalid empty event directory")

    def __len__(self):
        return len(self.spans) - 1

    def __getitem__(self, i):
        if not 0 <= i < len(self):
            raise IndexError(i)
        return self._get(self.spans[i])

    def _get(self, span):
        a, b, digest = span
        first = a // CAPACITY
        stop = (b + CAPACITY - 1) // CAPACITY
        missing = [i for i in range(first, stop) if i not in self.cache]
        if missing:
            frames = self.read(missing)
            if frames[:, 0].any():
                raise ValueError("Invalid continuation header")
            for i, picture in zip(missing, frames, strict=True):
                body = picture[1:].tobytes()
                if any(body[self.end - i * CAPACITY :]):
                    raise ValueError("Invalid video row padding")
                self.cache[i] = body
        block = b"".join(self.cache[i] for i in range(first, stop))
        raw = block[a % CAPACITY : b - first * CAPACITY]
        if sha256(raw).digest() != digest:
            raise ValueError("Video row checksum mismatch")
        return raw


_SLICE = re.compile(rb"\x00\x00\x00\x01([\x00-\x3f]).[\x80-\xff]", re.DOTALL)


def _parameters(packet):
    first = _SLICE.search(packet)
    if first is None or not packet.startswith(_VPS):
        raise ValueError("Missing HEVC parameters or picture")
    return packet[: first.start()]


def _standalone(packet, header):
    if packet.startswith(_AUD):
        if not header:
            raise ValueError("Missing preceding HEVC parameters")
        return header + packet[len(_AUD) :]
    return packet


def _index(video):
    """Associate each group with its most recent complete parameter prefix."""
    offsets = [m.start() for m in _BOUNDARY.finditer(video)]
    if not offsets or offsets[0] or video[: len(_VPS)] != _VPS:
        raise ValueError("Missing video memory header")
    offsets.append(len(video))
    headers = []
    header = None
    for i, pos in enumerate(offsets[:-1]):
        if video[pos : pos + len(_VPS)] == _VPS:
            first = _SLICE.search(video, pos + len(_VPS), offsets[i + 1])
            if first is None:
                raise ValueError("Missing video picture")
            header = video[pos : first.start()]
        headers.append(header)
    return offsets, headers


def _decode_packet(video, base=(), *, owner=None, learned=()):
    """Decode a complete packet for streams, or seek within a pinned reader."""
    if not video.startswith(_VPS) or video.count(_VPS) != 1:
        raise ValueError("Expected a single HEVC group")
    slices = list(_SLICE.finditer(video))
    n = len(slices)
    if not 1 <= n <= _MAX_PICTURES:
        raise ValueError("Invalid HEVC picture count")
    intra = all(16 <= m[1][0] >> 1 <= 21 for m in slices)
    partial = intra and n >= 5 and owner is not None
    if partial:
        # Access units share VPS/SPS/PPS. Keep the prefix and select only
        # the slices required by the requested byte range.
        offsets = [m.start() for m in slices] + [len(video)]
        prefix = video[: offsets[0]]

        def read(indices):
            packet = prefix + b"".join(
                video[offsets[i + 1] : offsets[i + 2]] for i in indices
            )
            values = vt_decode_y10(
                packet, expected_frames=len(indices), width=64, height=64
            )
            owner.decoded_frames += len(indices)
            if values.max() > 255:
                raise ValueError("Invalid continuation luma")
            return values.astype(np.uint8)

        frames = _pixels(video[: offsets[1]], 1)
        if frames[0, 0, :4].tobytes() != b"TVM6":
            owner.decoded_frames += 1
            partial = False
    if not partial:
        frames = _pixels(video, n, direct=intra)
    return _parse_frames(frames, n, intra, base, learned, read if partial else None)


def _parse_frames(frames, n, intra, base, learned, read=None):
    partial = read is not None
    line = frames[0, 0].tobytes()
    header = line[: _HEADER.size]
    magic, start, count, final, stream = _HEADER.unpack(header)
    body = frames[:, 1:].reshape(len(frames), CAPACITY)
    if magic == b"TVM6":
        if (
            not intra
            or n < 5
            or start % GROUP
            or not 1 <= count <= GROUP
            or final not in (0, 1)
            or (not final and count != GROUP)
            or line[_HEADER.size :] != _digest(header, body[:1], ()) + bytes(2)
        ):
            raise ValueError("Invalid video row manifest")
        if not partial:

            def read(indices):
                return frames[1:][indices]

        rows = _SeekRows(body[0].tobytes(), count, start, final, n - 1, read)
        if not partial:
            # Verify the entire group before streaming even its first row.
            result = _WideRows(rows)
            result.event_directory = rows.event_directory
            rows = result
        return stream, start, bool(final), rows, len(frames)
    if magic == b"TVM7" and (start != _LEARN_AT or final):
        raise ValueError("Invalid dictionary anchor")
    if magic == b"TVM8":
        if start <= _LEARN_AT:
            raise ValueError("Invalid dictionary reference")
        base = learned(stream) if callable(learned) else learned
        if not base:
            raise ValueError("Missing learned dictionary")
    elif magic == b"TVM3":
        if not start:
            raise ValueError("Missing initial video dictionary")
        if callable(base):
            base = base(stream)
        if not base:
            raise ValueError("Shared video requires the initial dictionary")
    else:
        base = ()
    if (
        magic not in (b"TVM1", b"TVM2", b"TVM3", b"TVM4", b"TVM5", b"TVM7", b"TVM8")
        or start % GROUP
        or not 1 <= count <= GROUP
        or (magic == b"TVM5" and not intra)
        or (magic not in (b"TVM4", b"TVM5") and n != (count if magic == b"TVM1" else 1))
        or final not in (0, 1, 3)
        or (final == 3 and magic not in (b"TVM2", b"TVM3", b"TVM8"))
        or (not final and count != GROUP)
        or frames[1:, 0].any()
        or line[_HEADER.size :] != _digest(header, body, base) + bytes(2)
    ):
        raise ValueError("Invalid video memory or changed pixels")
    if magic in (b"TVM4", b"TVM5"):
        decoded = _wide_rows(body.tobytes(), count, start, final)
    elif magic != b"TVM1":
        payload = body.tobytes()
        original_count = 0
        if magic == b"TVM7":
            original_count = payload[1]
            if not 0 < original_count < payload[0]:
                raise ValueError("Invalid original dictionary length")
            payload = payload[:1] + b"\0" + payload[2:]
        decoded = compact_page(payload, count, base, start, final)
        decoded.original_count = original_count
    else:
        decoded = [row.tobytes().rstrip(b"\0") for row in body]
    return stream, start, bool(final), decoded, n


def compact_page(body, count, base, start, final):
    """The final flag's second bit marks a checksummed directory in the padding."""
    directory = None
    if final == 3:
        size = int.from_bytes(body[-2:], "little") + 2
        if not 2 < size <= len(body):
            raise ValueError("Invalid event directory length")
        directory = EventDirectory.decode(body[-size:-2], start + count)
        body = body[:-size] + bytes(size)
    page = video_columns.Page(body, count, base)
    page.event_directory = directory
    return page


def decode_packet(video):
    """Return stream ID, first turn, final flag and original JSON bytes."""
    stream, start, final, rows, _ = _decode_packet(video)
    return stream, start, final, list(rows)


class VideoMemory:
    """Keep one decoded group and optionally the first picture dictionary."""

    _decode_pool = None

    def __init__(self, path, *, decode_workers=1):
        if type(decode_workers) is not int or not 1 <= decode_workers <= 4:
            raise ValueError("Expected one to four decoder workers")
        with open(path, "rb") as f:
            self.data = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            self.offsets, self.headers = _index(self.data)
            self._initialize(len(self.offsets) - 1)
            if decode_workers > 1:
                self._decode_pool = ThreadPoolExecutor(
                    max_workers=decode_workers, thread_name_prefix="tape-read"
                )
        except BaseException:
            self.close()
            raise

    learned = ()

    def _initialize(self, groups):
        if not groups:
            raise ValueError("Empty video history")
        self.groups = groups
        self.stream = None
        self.base = None
        self.decoded_frames = 0
        self._load(groups - 1)
        self.event_directory = getattr(self.cache, "event_directory", None)
        self.size = self.group * GROUP + len(self.cache)
        self.rows = self

    def _packet(self, group):
        a, b = self.offsets[group : group + 2]
        return _standalone(self.data[a:b], self.headers[group])

    def _dictionary(self, stream):
        if self.base is None:
            identity, start, final, rows, pictures = _decode_packet(self._packet(0))
            if identity != stream or start != 0 or final != (self.groups == 1):
                raise ValueError("Invalid initial video dictionary")
            self.decoded_frames += pictures
            self.base = (
                tuple(rows.table) if isinstance(rows, video_columns.Page) else ()
            )
        return self.base

    def _learned_dictionary(self, stream):
        if not self.learned:
            if self.groups <= _LEARN_AT // GROUP:
                raise ValueError("Missing dictionary anchor")
            identity, start, _, rows, pictures = _decode_packet(
                self._packet(_LEARN_AT // GROUP)
            )
            if (
                stream != identity
                or start != _LEARN_AT
                or not getattr(rows, "original_count", 0)
            ):
                raise ValueError("Invalid learned dictionary")
            self.decoded_frames += pictures
            self.learned = tuple(rows.table)
            self.base = self.learned[: rows.original_count]
        return self.learned

    def _load(self, group):
        decoded = _decode_packet(
            self._packet(group),
            self._dictionary,
            owner=weakref.proxy(self),
            learned=self._learned_dictionary,
        )
        self._accept(group, decoded)

    def _accept(self, group, decoded):
        stream, start, final, rows, pictures = decoded
        if (
            start != group * GROUP
            or final != (group == self.groups - 1)
            or self.stream is not None
            and self.stream != stream
        ):
            raise ValueError("Missing, reordered or mixed video groups")
        if getattr(rows, "original_count", 0):
            self.learned = tuple(rows.table)
            self.base = self.learned[: rows.original_count]
        self.stream = stream
        self.cache = rows
        self.group = group
        self.decoded_frames += pictures

    def __len__(self):
        return self.size

    def recall(self, turn):
        if type(turn) is not int or not 0 <= turn < self.size:
            raise IndexError(turn)
        group, offset = divmod(turn, GROUP)
        if group != self.group:
            self._load(group)
        return json.loads(self.cache[offset])

    def recall_many(self, turns):
        """Decode independent requested groups in batches, returning isolated rows in caller order."""
        turns = list(turns)
        groups = {}
        for t in turns:
            if type(t) is not int or not 0 <= t < self.size:
                raise IndexError(t)
            groups.setdefault(t // GROUP, set()).add(t)
        if len(groups) <= 1:
            return [self.recall(t) for t in turns]
        raw = {}

        def capture(group):
            for t in groups[group]:
                raw[t] = self.cache[t % GROUP]

        if self.group in groups:
            capture(self.group)
            del groups[self.group]
        pending = []

        def unpack(batch):
            y = vt_decode_y10(
                b"".join(packet for _, packet in batch),
                expected_frames=len(batch),
                width=64,
                height=64,
            )
            return batch, y

        def drain():
            if not pending:
                return
            # Only immutable packet bytes cross threads. The owner alone
            # validates stream order, establishes dictionaries and updates cache.
            if self._decode_pool is not None and len(pending) > 8:
                batches = self._decode_pool.map(
                    unpack, (pending[i : i + 8] for i in range(0, len(pending), 8))
                )
            else:
                batches = [unpack(pending)]
            for batch, y in batches:
                split = _unpack_split(y) if (y[:, 0, 0] == 516).all() else None
                for i, (group, _) in enumerate(batch):
                    frames = (
                        split[i : i + 1]
                        if split is not None
                        else _normalize_luma(y[i : i + 1])
                    )
                    self._accept(
                        group,
                        _parse_frames(
                            frames, 1, True, self._dictionary, self._learned_dictionary
                        ),
                    )
                    capture(group)
            pending.clear()

        for group in sorted(groups):
            # A staged tail may have no encoded packet yet. Wide groups keep
            # their selective continuation reader and original integrity checks.
            if group == self.groups - 1 and getattr(self, "tail", None) is not None:
                self._load(group)
                capture(group)
                continue
            packet = self._packet(group)
            first = _SLICE.search(packet)
            if (
                not first
                or not 16 <= first[1][0] >> 1 <= 21
                or _SLICE.search(packet, first.end())
            ):
                self._load(group)
                capture(group)
                continue
            if not packet.startswith(_VPS) or packet.count(_VPS) != 1:
                raise ValueError("Expected a single HEVC group")
            pending.append((group, packet))
            if len(pending) == 32:
                drain()
        drain()
        return [json.loads(raw[t]) for t in turns]

    __getitem__ = recall

    def close(self):
        if self._decode_pool is not None:
            self._decode_pool.shutdown()
            self._decode_pool = None
        self.data.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@cache
def _clone_function():
    if sys.platform != "darwin":
        return None
    # macOS sys/fcntl.h AT_FDCWD and sys/clonefile.h CLONE_NOOWNERCOPY.
    clone = getattr(ctypes.CDLL(None), "fclonefileat", None)
    if clone is None:
        return None
    clone.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    clone.restype = ctypes.c_int
    return clone


def _clone_file(source, destination):
    """Clone the writer's pinned inode where the filesystem supports it."""
    clone = _clone_function()
    return (
        clone is not None
        and clone(source.fileno(), -2, os.fsencode(destination), 2) == 0
    )


class _JournalReader(VideoMemory):
    """Pin the published file. Reuse known packet boundaries between turns."""

    def __init__(self, file, offsets, headers, stream, batch, base, directory):
        self.headers = headers
        self.file = file
        self.offsets = offsets
        self.groups = len(offsets) - 1
        self.group = self.groups - 1
        self.stream = stream
        self.cache = batch
        self.size = self.group * GROUP + len(batch)
        # An empty tuple records a verified wide first group. None means
        # the writer has not yet resolved the original dictionary.
        self.base = base if self.group else None
        self.event_directory = directory
        self.decoded_frames = 0

    @property
    def rows(self):
        return self

    def _packet(self, group):
        a, b = self.offsets[group : group + 2]
        return _standalone(os.pread(self.file.fileno(), b - a, a), self.headers[group])

    def close(self):
        self.file.close()


def _copy_prefix(old, target, size):
    if not isinstance(old, _JournalReader):
        target.write(memoryview(old.data)[:size])
        return
    old.file.seek(0)
    while size:
        chunk = old.file.read(min(size, 1 << 20))
        if not chunk:
            raise OSError("Truncated video prefix")
        target.write(chunk)
        size -= len(chunk)


class VideoJournal:
    """Single-writer playable campaign. Copy sealed video groups unchanged."""

    verbatim = True
    _closer = None
    _pending_close = None

    def __init__(
        self,
        path,
        *,
        columns=False,
        shared=False,
        indexed=False,
        word_index=False,
        centered=False,
        nibbles=False,
    ):
        self.nibbles = nibbles
        self.centered = centered
        indexed = indexed or word_index
        shared = shared or indexed
        self.shared = shared
        self.columns = columns or shared
        self.path = Path(path)
        self.reader = VideoMemory(path) if self.path.exists() else None
        self.event_directory = None
        if indexed:
            self.event_directory = self.reader.event_directory if self.reader else None
            if self.event_directory is not None and (
                not word_index or self.event_directory.word_filters is not None
            ):
                self.event_directory.resume(self.reader)
            else:
                self.event_directory = EventDirectory(word_index=word_index)
                if self.reader:
                    for turn, (state, events) in enumerate(self.reader):
                        self.event_directory.add(turn, state, events)
        self.encoder = None
        self._wide_cache = {}
        self._expand = lru_cache(GROUP)(video_columns.Page.expand_text)
        self.rows = self

    def __len__(self):
        return len(self.reader) if self.reader else 0

    def recall(self, turn):
        if self.reader is None:
            raise IndexError(turn)
        return self.reader.recall(turn)

    def recall_many(self, turns):
        if self.reader is None:
            return [self.recall(t) for t in turns]
        return self.reader.recall_many(turns)

    __getitem__ = recall

    def record(self, state, events):
        copy, raw = checked_row(state, events)
        directory = self.event_directory
        if directory is not None:
            directory = directory.extended(len(self), *copy)
        self._record_chunk([raw.encode()], directory)

    def _record_chunk(self, rows, directory, stream_id=None):
        """Replace the last group and append a bounded batch in one publication."""
        if not 1 <= len(rows) <= MAX_BATCH_GROUPS * GROUP:
            raise ValueError("Invalid video publication size")
        stream, start, tail, base = self._tail()
        if stream_id is not None:
            if len(self) and stream_id != stream:
                raise ValueError("Wrong video stream")
            stream = stream_id
        tail.extend(rows)
        learned = self.reader.learned if self.shared and self.reader else ()
        # Learn only when group three becomes immutable. Read at most two
        # earlier compact groups and include groups formed in this publication.
        learn = (
            self.shared and start <= _LEARN_AT and start + len(tail) > _LEARN_AT + GROUP
        )
        seed = set()
        if learn and base:
            seed.update(base)
            for group in range(1, start // GROUP):
                identity, first, _, page, _ = _decode_packet(
                    self.reader._packet(group), base
                )
                if identity != stream or first != group * GROUP:
                    raise ValueError("Wrong training group")
                if isinstance(page, video_columns.Page):
                    seed.update(page.table)
        packets = []
        compact = []
        for pos in range(0, len(tail), GROUP):
            batch = tail[pos : pos + GROUP]
            final = pos + GROUP >= len(tail)
            if sum(map(len, batch)) + len(batch) - 1 > WIDE_LIMIT:
                raise ValueError(
                    f"Video group at turn {start + pos} exceeds {WIDE_LIMIT} bytes"
                )
            pixels, table, packed = _prepare(
                stream,
                start + pos,
                batch,
                final,
                self.columns,
                base,
                directory if final else None,
                self._expand,
                seed=seed if start + pos == _LEARN_AT else (),
                learned=learned,
            )
            if learn and (base or not (start + pos)) and start + pos < _LEARN_AT:
                seed.update(table)
            if start + pos == _LEARN_AT and pixels[0, 0, :4].tobytes() == b"TVM7":
                learned = table
            if packed:
                if final:
                    self._wide_cache.clear()
                compact.append(pixels[0])
                if final:
                    packets.extend(
                        _compact(
                            self.encoder,
                            compact,
                            centered=self.centered,
                            nibbles=self.nibbles,
                        )
                    )
            elif (
                final
                and compact
                and pixels[0, 0, :4].tobytes() == b"TVM5"
                and len(compact) + len(pixels) <= 32
            ):
                packets.extend(
                    _compact(
                        self.encoder,
                        compact,
                        tail=pixels,
                        reuse=self._wide_cache,
                        nibbles=self.nibbles,
                    )
                )
            else:
                if compact:
                    packets.extend(
                        _compact(
                            self.encoder,
                            compact,
                            centered=self.centered,
                            nibbles=self.nibbles,
                        )
                    )
                    compact.clear()
                # Sealing a page can reuse the old tail. Keep its index
                # pictures available until the new final group is verified.
                reuse = self._wide_cache if final else self._wide_cache.copy()
                packets.append(_grid(self.encoder, pixels, start + pos, reuse))
            if self.shared and start + pos == 0 and not final:
                base = table
        self._publish(packets, stream, batch, base, directory)
        self.reader.learned = learned
        self.event_directory = directory

    def _tail(self):
        old = self.reader
        if self.encoder is None:
            self.encoder = LiveEncoder(64, 64, quality=100)
        start = ((len(self) - 1) // GROUP) * GROUP if old else 0
        if old and old.group != start // GROUP:
            old._load(start // GROUP)
        batch = list(old.cache) if old else []
        stream = old.stream if old else os.urandom(16)
        base = old._dictionary(stream) if self.shared and start else ()
        return stream, start, batch, base

    def _append(self, row):
        if len(row) > WIDE_LIMIT:
            raise ValueError(f"Turn {len(self)} exceeds {WIDE_LIMIT} bytes")
        stream, start, batch, base = self._tail()
        sealed = None
        if len(batch) == GROUP:
            sealed, table = _encode(
                self.encoder,
                stream,
                start,
                batch,
                False,
                self.columns,
                base,
                reuse=self._wide_cache,
                expand=self._expand,
            )
            if self.shared and not start:
                base = table
            start += GROUP
            batch = []
        if sum(map(len, batch)) + len(batch) + len(row) > WIDE_LIMIT:
            raise ValueError(f"Video group at turn {start} exceeds {WIDE_LIMIT} bytes")
        batch.append(row)
        return stream, start, batch, base, sealed

    def _finish_close(self):
        # Bound retired files to one. Report cleanup failures before replacing
        # another file, or on shutdown if this was the last turn.
        if self._pending_close is not None:
            pending, self._pending_close = self._pending_close, None
            pending.result()

    def _retire(self, old):
        if not isinstance(old, _JournalReader):
            old.close()
            return
        # The verified replacement is already visible. The old file has no
        # pending writes. Its last close can wait for filesystem reclamation.
        try:
            if self._closer is None:
                self._closer = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="tape-close"
                )
            self._pending_close = self._closer.submit(old.close)
        except RuntimeError:
            old.close()

    def _publish(self, tail, stream, batch, base, directory):
        self._finish_close()
        old = self.reader
        offsets = old.offsets[:-1] if old else [0]
        prefix = offsets[-1]
        headers = old.headers[:-1] if old else []
        for i, packet in enumerate(tail):
            header = _parameters(packet)
            if (
                self.shared
                and headers
                and header == headers[-1]
                and 16 <= packet[len(header) + 4] >> 1 <= 21
            ):
                tail[i] = _AUD + packet[len(header) :]
                header = headers[-1]
            headers.append(header)
        tmp = self.path.with_name(".tape-" + secrets.token_hex(16))
        pinned = isinstance(old, _JournalReader)
        cloned = prefix >= _CLONE_MIN and pinned and _clone_file(old.file, tmp)
        if not cloned:
            fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            if cloned:
                fd = os.open(tmp, os.O_RDWR | os.O_NOFOLLOW)
            f = os.fdopen(fd, "r+b")
            try:
                if cloned:
                    end = prefix + sum(map(len, tail))
                    if end < old.offsets[-1]:
                        f.truncate(end)
                    f.seek(prefix)
                elif prefix:
                    _copy_prefix(old, f, prefix)
                for packet in tail:
                    f.write(packet)
                    offsets.append(offsets[-1] + len(packet))
                # The encoder already decoded and compared the source pixels.
                # Verify the actual changed file bytes before publishing them.
                f.seek(prefix)
                if f.read() != b"".join(tail):
                    raise OSError("Video tail write mismatch")
                updated = _JournalReader(
                    f,
                    offsets,
                    headers,
                    stream,
                    batch,
                    base if self.shared else None,
                    directory,
                )
                tmp.replace(self.path)
            except BaseException:
                f.close()
                raise
            self.reader = updated
            if old:
                self._retire(old)
        finally:
            tmp.unlink(missing_ok=True)

    def close(self):
        self._wide_cache.clear()
        self._expand.cache_clear()
        try:
            self._finish_close()
        finally:
            if self._closer is not None:
                self._closer.shutdown()
                self._closer = None
            try:
                if self.reader:
                    self.reader.close()
            finally:
                if self.encoder:
                    self.encoder.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class _PacketMemory(VideoMemory):
    """Sealed packets plus one writable group, with the same seek logic as a file."""

    def __init__(self, parts):
        self.parts = list(parts)
        self.tail = None
        if self.parts:
            self._initialize(len(self.parts))
        else:
            self.decoded_frames = 0
            self.rows = self
            self.size = 0

    def _load(self, group):
        if self.tail is not None and group == self.groups - 1:
            self.group, self.cache = group, self.tail
            return
        super()._load(group)

    def replace_tail(self, stream, start, batch, base, sealed, video):
        # Both _encode paths check their source pixels by hardware decode.
        # Reuse the verified JSON bytes instead of decoding those pixels again.
        self.parts[-1:] = [sealed, video] if sealed else [video]
        self.stream = stream
        self.base = base if start else None
        self.groups = len(self.parts)
        self.group = self.groups - 1
        self.tail = self.cache = batch
        self.size = start + len(batch)

    def _packet(self, group):
        return self.parts[group]

    def close(self):
        self.parts = []
        self.tail = None
        self.cache = ()
        self.base = None
        self.size = 0


class VideoBuffer(VideoJournal):
    """Single-writer HEVC in process memory. Only save() writes a campaign file."""

    def __init__(self, path=None, *, staged=False):
        self.staged = staged
        self.event_directory = None
        self.shared = self.columns = True
        self.path = Path(path) if path is not None else None
        self.encoder = self.reader = None
        self._wide_cache = {}
        self._expand = lru_cache(GROUP)(video_columns.Page.expand_text)
        self.rows = self
        if self.path is not None and self.path.exists():
            with VideoMemory(self.path) as source:
                parts = tuple(source._packet(i) for i in range(source.groups))
            self.reader = _PacketMemory(parts)
            self.event_directory = self.reader.event_directory
            if self.event_directory is not None:
                self.event_directory.resume(self.reader)

    @classmethod
    def from_bytes(cls, video, *, staged=False):
        """Load a complete trusted Annex B save without opening a file."""
        if not isinstance(video, bytes) or not video.startswith(_VPS):
            raise ValueError("Expected an HEVC video memory")
        game = cls(staged=staged)
        offsets, headers = _index(video)
        game.reader = _PacketMemory(
            _standalone(video[offsets[i] : offsets[i + 1]], header)
            for i, header in enumerate(headers)
        )
        game.event_directory = game.reader.event_directory
        if game.event_directory is not None:
            game.event_directory.resume(game.reader)
        return game

    @classmethod
    def from_rows(cls, rows, *, staged=False):
        game = cls(staged=staged)
        game.reader = _PacketMemory(
            tuple(packets(rows, shared=True, batch_size=16, pipeline=True))
        )
        return game

    def record(self, state, events):
        copy, raw = checked_row(state, events)
        stream, start, batch, base, sealed = self._append(raw.encode())
        directory = self.event_directory
        if directory is not None:
            directory = directory.extended(len(self), *copy)
        video = None
        if not self.staged:
            video, _ = _encode(
                self.encoder,
                stream,
                start,
                batch,
                True,
                True,
                base,
                directory,
                self._wide_cache,
                self._expand,
            )
        if self.reader is None:
            self.reader = _PacketMemory(())
        self.reader.replace_tail(stream, start, batch, base, sealed, video)
        self.event_directory = self.reader.event_directory = directory

    def snapshot(self):
        """Seal any staged turns and return immutable references to the video."""
        reader = self.reader
        if not reader:
            return ()
        if reader.parts[-1] is None:
            start = (reader.groups - 1) * GROUP
            video, _ = _encode(
                self.encoder,
                reader.stream,
                start,
                reader.tail,
                True,
                True,
                reader.base or (),
                self.event_directory,
                self._wide_cache,
                self._expand,
            )
            reader.parts[-1] = video
        return tuple(reader.parts)

    def save(self, path=None):
        target = Path(path) if path is not None else self.path
        if target is None or not self.reader:
            raise ValueError("A destination and a nonempty video are required")
        _write_packets(target, self.snapshot())
        self.path = target

    def close(self):
        super().close()
        self.reader = self.encoder = None
        self.event_directory = None


def receive(source):
    """Yield verified JSON bytes from a trusted binary HEVC pipe, one group at a time."""
    read = getattr(source, "read1", source.read)
    pending = bytearray()
    expected = 0
    base = ()
    identity = None
    learned = ()
    header = None
    final = False
    while True:
        chunk = read(65536)
        pending.extend(chunk)
        while pending:
            marker = _BOUNDARY.search(pending, len(_VPS))
            if marker:
                boundary = marker.start()
            else:
                if len(pending) > _MAX_PACKET:
                    raise ValueError("Oversized video group")
                if chunk:
                    break
                boundary = len(pending)
            packet = bytes(pending[:boundary])
            if packet.startswith(_VPS):
                header = _parameters(packet)
            stream, start, last, rows, _ = _decode_packet(
                _standalone(packet, header), base, learned=learned
            )
            if getattr(rows, "original_count", 0):
                learned = tuple(rows.table)
                if learned[: rows.original_count] != base:
                    raise ValueError("Mismatched dictionary prefix")
            if not expected and isinstance(rows, video_columns.Page):
                base = tuple(rows.table)
            if (
                final
                or start != expected
                or (identity is not None and stream != identity)
            ):
                raise ValueError("Discontinuous video stream")
            identity = stream
            final = last
            expected += len(rows)
            del pending[:boundary]
            yield from rows
        if not chunk:
            if not final:
                raise ValueError("Incomplete video stream")
            return
