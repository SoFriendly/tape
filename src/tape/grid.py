"""Indexed exact discrete grids. Each block begins with an independent snapshot."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from operator import index
from pathlib import Path
from struct import Struct
from tempfile import NamedTemporaryFile

import numpy as np
import zstandard as zstd

from .vt_native import LiveEncoder, vt_decode_grid, vt_decode_labels, vt_encode_y10

_HEADER = Struct("<4sBIIIII")
_LAYOUT = Struct("<II")
_ENTRY = Struct("<QQ32s")
_MASK_DIGEST = ("mask-steps", "mask-motion")
_SPARSE = ("sparse-steps", "sparse-motion", *_MASK_DIGEST)
_MASK_SHAPE = Struct("<III")
_MASK_LENGTH = Struct("<I")
_CODECS = (
    "hevc",
    "xor",
    "zstd",
    "motion",
    "aligned",
    "steps",
    "motion-steps",
    *_SPARSE,
)
_MOTION = ("motion", "motion-steps", "sparse-motion", "mask-motion")
_VIDEO = ("hevc", *_MOTION)
_LIMIT = 1 << 29


def _decode(video, shape):
    n, h, w = shape
    return vt_decode_labels(video, expected_frames=n, width=w, height=h)


def _aligned(out, previous, dx, dy):
    """XOR only the viewport overlap. Newly exposed edges stay absolute."""
    h, w = out.shape
    if abs(dx) >= w or abs(dy) >= h:
        return
    out[max(-dy, 0) : h - max(dy, 0), max(-dx, 0) : w - max(dx, 0)] ^= previous[
        max(dy, 0) : h - max(-dy, 0), max(dx, 0) : w - max(-dx, 0)
    ]


def _predict(out, reference, origins):
    if origins.ndim == 4:
        _, rows, cols, _ = origins.shape
        h, w = out.shape[1] // rows, out.shape[2] // cols
        for r, c in np.ndindex(rows, cols):
            tile = np.s_[:, r * h : (r + 1) * h, c * w : (c + 1) * w]
            _predict(out[tile], reference[tile], origins[:, r, c])
        return
    moves = np.diff(origins.astype(np.int64), axis=0)
    for i, (x, y) in enumerate(moves, 1):
        _aligned(out[i], reference[i - 1], int(x), int(y))


def _recover(video, shape, codec):
    if codec in _MOTION:
        n, h, w = shape
        return vt_decode_grid(video, expected_frames=n, height=h, width=w)
    return _decode(video, shape)


def _steps(source):
    delta = source.copy()
    # Modulo 256 retains wraparound and signed one-cell movement.
    delta[1:] -= source[:-1]
    # Keep -1, 0 and +1 adjacent in video luma.
    delta[1:] ^= 128
    return delta


def _integrate(out):
    out[1:] ^= 128
    if out.ndim == 2 and out.shape[1] <= 64:
        return np.add.accumulate(out, axis=0, dtype=np.uint8, out=out)
    for i in range(1, len(out)):
        out[i] += out[i - 1]
    return out


def _pack(source, codec, quality, level, origins=None):
    if codec == "aligned":
        delta = source.copy()
        _predict(delta, source, origins)
        return b"", zstd.ZstdCompressor(level=level).compress(delta)
    if codec == "zstd":
        return b"", zstd.ZstdCompressor(level=level).compress(source)
    if codec == "steps":
        return b"", zstd.ZstdCompressor(level=level).compress(_steps(source))
    if codec == "xor":
        delta = source.copy()
        delta[1:] ^= source[:-1]
        return b"", zstd.ZstdCompressor(level=level).compress(delta)
    video = vt_encode_y10(
        source.astype(np.uint16) * 128,
        quality=quality,
        keyframe_flags=np.zeros(len(source), dtype=np.uint8),
    )
    return video, _repairs(video, source, codec, level)


def _repairs(video, source, codec, level):
    restored = _recover(video, source.shape, codec)
    if np.array_equal(source, restored):
        return b""
    restored ^= source
    return zstd.ZstdCompressor(level=level).compress(restored)


def _frame_digest(frames, codec):
    """Hash an injective representation of the reconstructed byte grid."""
    if codec not in _MASK_DIGEST:
        return sha256(frames).digest()
    n, h, w = frames.shape
    flat = frames.reshape(n, -1)
    active = flat.max(axis=0) != 0
    # Recompute from logical frames, never trust the stored compression mask.
    # Dense data takes the direct path to avoid a large temporary gather.
    check = sha256(b"TMSK" + _MASK_SHAPE.pack(n, h, w))
    if np.count_nonzero(active) * 4 >= active.size:
        check.update(b"D")
        check.update(frames)
    else:
        check.update(b"S")
        check.update(np.packbits(active))
        # Column-major order puts each active slot's history together.
        check.update(np.ascontiguousarray(flat[:, np.flatnonzero(active)].T))
    return check.digest()


def _compact(source, level, *, threshold=0.25):
    """Lay out one contiguous time series per nonempty grid cell."""
    n, h, w = source.shape
    flat = source.reshape(n, -1)
    mask = flat.max(axis=0) != 0
    # Zero mask length marks a dense block with ordinary centered steps.
    if np.count_nonzero(mask) >= mask.size * threshold:
        return _MASK_LENGTH.pack(0), source
    bitmap = zstd.ZstdCompressor(level=level).compress(np.packbits(mask))
    indices = np.flatnonzero(mask)
    values = _steps(flat[:, indices]).T
    count = max(1, (values.size + h * w - 1) // (h * w))
    packed = np.full((count, h, w), 128, np.uint8)
    packed.ravel()[: values.size] = values.ravel()
    return _MASK_LENGTH.pack(len(bitmap)) + bitmap, packed


def _split_sparse(side, shape):
    n, h, w = shape
    if not isinstance(side, bytes) or len(side) < _MASK_LENGTH.size:
        raise OSError("Missing sparse grid mask")
    end = _MASK_LENGTH.size + _MASK_LENGTH.unpack_from(side)[0]
    if end == _MASK_LENGTH.size:
        return None, shape, side[end:]
    bitmap = side[_MASK_LENGTH.size : end]
    try:
        if end > len(side) or zstd.frame_content_size(bitmap) != h * w // 8:
            raise OSError("Invalid sparse grid mask length")
        raw = zstd.ZstdDecompressor().decompress(bitmap, allow_extra_data=False)
    except zstd.ZstdError as exc:
        raise OSError("Corrupt sparse grid mask") from exc
    indices = np.flatnonzero(np.unpackbits(np.frombuffer(raw, np.uint8)))
    count = max(1, (len(indices) * n + h * w - 1) // (h * w))
    return indices, (count, h, w), side[end:]


def _expand(packed, indices, shape):
    n = shape[0]
    values = packed.ravel()[: len(indices) * n].reshape(len(indices), n).T.copy()
    out = np.zeros(shape, np.uint8)
    out.reshape(n, -1)[:, indices] = _integrate(values)
    return out


def _repair_picture(out, side):
    if side:
        raw = zstd.ZstdDecompressor().decompress(side, max_output_size=out.size)
        out ^= np.frombuffer(raw, dtype=np.uint8).reshape(out.shape)
    return out


def _unpack(video, side, shape, codec, origins=None):
    if codec in _SPARSE:
        indices, packed_shape, payload = _split_sparse(side, shape)
        if indices is None:
            mode = "motion-steps" if codec in _MOTION else "steps"
            return _unpack(video, payload, shape, mode)
        mode = "motion" if codec in _MOTION else "zstd"
        packed = _unpack(video, payload, packed_shape, mode)
        return _expand(packed, indices, shape)
    if codec == "motion-steps":
        return _integrate(_unpack(video, side, shape, "motion"))
    if codec in _VIDEO:
        return _repair_picture(_recover(video, shape, codec), side)
    raw = zstd.ZstdDecompressor().decompress(side, max_output_size=int(np.prod(shape)))
    diff = np.frombuffer(raw, dtype=np.uint8).reshape(shape)
    if codec == "zstd":
        return diff
    out = diff.copy()
    if codec == "aligned":
        _predict(out, out, origins)
        return out
    if codec == "steps":
        return _integrate(out)
    for i in range(1, len(out)):
        out[i] ^= out[i - 1]
    return out


def _verified(blocks, states, origins, interval, codec, quality, level, encoder):
    """Keep only one future encode in flight while verifying the current block."""

    if codec in _SPARSE:
        for start in blocks:
            source = np.stack(states[start : start + interval])
            # Packing still saves hardware frame submissions at 25% density.
            threshold = 0.5 if codec in _MOTION else 0.25
            prefix, packed = _compact(source, level, threshold=threshold)
            # Verify both the temporal transform and the physical frames.
            indices, packed_shape, _ = _split_sparse(prefix, source.shape)
            mode = "motion" if codec in _MOTION else "zstd"
            if indices is None:
                mode = "motion-steps" if codec in _MOTION else "steps"
            elif packed_shape != packed.shape or not np.array_equal(
                _expand(packed, indices, source.shape), source
            ):
                raise ValueError(f"Sparse transform failed at block {start}")
            ((video, side, _),) = _verified(
                [0], packed, None, len(packed), mode, quality, level, encoder
            )
            yield video, prefix + side, _frame_digest(source, codec)
        return

    def encode(start):
        source = np.stack(states[start : start + interval])
        inputs = _steps(source) if codec == "motion-steps" else source
        return source, inputs, encoder.encode_grid(inputs)

    worker = None
    if encoder and len(blocks) > 1 and interval * states[0].nbytes <= _LIMIT // 2:
        worker = ThreadPoolExecutor(max_workers=1)
    pending = None
    try:
        for start in blocks:
            positions = None if origins is None else origins[start : start + interval]
            if encoder:
                source, inputs, video = pending.result() if pending else encode(start)
                if worker and start + interval < len(states):
                    pending = worker.submit(encode, start + interval)
                side = _repairs(video, inputs, codec, level)
            else:
                source = np.stack(states[start : start + interval])
                video, side = _pack(source, codec, quality, level, positions)
            # An empty repair stream means _repairs already compared every
            # decoded byte. Reconstruct repaired blocks independently.
            if (codec not in _VIDEO or side) and not np.array_equal(
                _unpack(video, side, source.shape, codec, positions), source
            ):
                raise ValueError(f"Verification failed at block {start}")
            yield video, side, sha256(source).digest()
    finally:
        if worker:
            worker.shutdown(wait=True)


def write_grid(
    path,
    states,
    maximum,
    *,
    codec="hevc",
    interval=100,
    quality=90,
    level=9,
    origins=None,
):
    if not states or type(interval) is not int or not 1 <= interval <= 0xFFFFFFFF:
        raise ValueError("Expected at least one frame and a positive block interval")
    if codec not in _CODECS or not 1 <= quality <= 100:
        raise ValueError("Invalid grid codec or quality")
    if codec == "hevc" and maximum > 7:
        raise ValueError(
            "For labels above 7 choose motion, xor, steps, aligned or zstd"
        )
    n = len(states)
    if codec in _MOTION:
        interval = min(interval, 64)
    if codec == "aligned" and origins is None:
        raise ValueError("Aligned prediction requires one (x,y) origin per turn")
    h, w = states[0].shape
    layout = coords = b""
    if origins is not None:
        origins = np.asarray(origins)
        if origins.ndim == 4 and origins.shape[0] == n and origins.shape[-1] == 2:
            rows, cols = origins.shape[1:3]
            if not rows or not cols or h % rows or w % cols:
                raise ValueError("View layout must divide the recorded grid")
            layout = _LAYOUT.pack(rows, cols)
        elif origins.shape != (n, 2):
            raise ValueError("Expected origins for every turn and view")
        if (
            origins.dtype.kind not in "iu"
            or int(origins.min()) < -(2**31)
            or int(origins.max()) >= 2**31
        ):
            raise ValueError("Expected signed 32-bit (x,y) origins")
        origins = origins.astype("<i4", copy=True)
        coords = layout + origins.tobytes()
    if h * w * min(interval, n) > _LIMIT:
        raise ValueError("Reduce the block interval")
    path = Path(path)
    header = _HEADER.pack(
        b"TGR4" if layout else b"TGR3" if coords else b"TGR2",
        _CODECS.index(codec),
        n,
        h,
        w,
        maximum,
        interval,
    )
    blocks = range(0, n, interval)
    entries = bytearray()
    tmp = None
    encoder = LiveEncoder(w, h, quality) if codec in _MOTION else None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            f.seek(len(header) + 32 + len(coords) + len(blocks) * _ENTRY.size)
            with closing(
                _verified(
                    blocks, states, origins, interval, codec, quality, level, encoder
                )
            ) as verified:
                for video, side, checksum in verified:
                    entries.extend(_ENTRY.pack(len(video), len(side), checksum))
                    f.write(video)
                    f.write(side)
            f.seek(0)
            f.write(header)
            f.write(sha256(header + coords + entries).digest())
            f.write(coords)
            f.write(entries)
        tmp.replace(path)
    finally:
        if encoder:
            encoder.close()
        if tmp:
            tmp.unlink(missing_ok=True)


class GridReader:
    """Single-block cache. Reads only the index on open, then one block per miss."""

    def __init__(self, path):
        self._initialize(Path(path).open("rb"), None)  # noqa: SIM115 - owned until close()

    @classmethod
    def from_index(cls, manifest, read_at):
        """Open a shared index. read_at(offset, length) returns exact archive bytes.

        Both inputs must refer to the same immutable snapshot. Transport ownership
        and authentication stay with the caller. Cache one verified block.
        """
        if not callable(read_at):
            raise TypeError("Expected a range reader")
        reader = cls.__new__(cls)
        reader._initialize(BytesIO(manifest), read_at)
        return reader

    def export_index(self):
        """Return just the header, optional origins and verified block directory."""
        self.file.seek(0)
        return self.file.read(self.entries[0][0])

    def _initialize(self, file, read_at):
        self.file = file
        self._read_at = read_at
        try:
            self._read_header()
        except BaseException:
            self.close()
            raise
        self.cached = None
        self.block = None
        self.decoded_frames = 0

    def _read_header(self):
        f = self.file
        size = f.seek(0, 2)
        f.seek(0)
        header = f.read(_HEADER.size)
        if len(header) != _HEADER.size or header[:4] not in (b"TGR2", b"TGR3", b"TGR4"):
            raise ValueError("Use save_indexed to create an indexed grid")
        _, codec, n, h, w, self.maximum, self.interval = _HEADER.unpack(header)
        if (
            codec >= len(_CODECS)
            or not n
            or not self.interval
            or not h
            or not w
            or w % 64
            or h % 64
            or h * w * min(n, self.interval) > _LIMIT
        ):
            raise ValueError("Invalid grid dimensions or codec")
        self.codec = _CODECS[codec]
        self.shape = (n, h, w)
        length = ((n + self.interval - 1) // self.interval) * _ENTRY.size
        digest = f.read(32)
        layout = b""
        shape = (n, 2)
        self.layout = (1, 1)
        if header[:4] == b"TGR4":
            layout = f.read(_LAYOUT.size)
            if len(layout) != _LAYOUT.size:
                raise ValueError("Truncated view layout")
            rows, cols = _LAYOUT.unpack(layout)
            if not rows or not cols or h % rows or w % cols:
                raise ValueError("Invalid view layout")
            self.layout = (rows, cols)
            shape = (n, rows, cols, 2)
        coord_size = (
            n * 8 * self.layout[0] * self.layout[1] if header[:4] != b"TGR2" else 0
        )
        if self.codec == "aligned" and not coord_size:
            raise ValueError("Missing origins")
        if length + coord_size + f.tell() > size:
            raise ValueError("Truncated index")
        coords = f.read(coord_size)
        self.origins = (
            np.frombuffer(coords, dtype="<i4").reshape(shape) if coords else None
        )
        data = f.read(length)
        if sha256(header + layout + coords + data).digest() != digest:
            raise ValueError("Index verification failed")
        self.entries = []
        pos = f.tell()
        for video, side, checksum in _ENTRY.iter_unpack(data):
            if (self.codec in _VIDEO) != bool(video) or not video + side:
                raise ValueError("Invalid grid block")
            self.entries.append((pos, video, side, checksum))
            pos += video + side
        if self._read_at is not None:
            if f.tell() != size:
                raise ValueError("Unexpected bytes after grid index")
        elif pos != size:
            raise ValueError("Invalid grid file size")

    def __len__(self):
        return self.shape[0]

    def observed_at(self, x, y, turn):
        """Observation at this turn only. Unseen cells need no block read."""
        return self._observation(x, y, index(turn), exact=True)

    def last_seen(self, x, y, *, at_or_before=None):
        """Latest (turn, label) observed at world cell (x, y), or None."""
        return self._observation(x, y, at_or_before, exact=False)

    def view(self, row, column):
        """Borrow a single camera and the parent's shared block cache."""
        return GridView(self, row, column)

    def reports_at(self, x, y, turn):
        """Return every observer's label, preserving disagreements."""
        hit = self._reports(x, y, index(turn), exact=True)
        return {} if hit is None else hit[1]

    def last_reports(self, x, y, *, at_or_before=None):
        """Latest visible turn and all reports from that turn, or None."""
        return self._reports(x, y, at_or_before, exact=False)

    def _reports(self, x, y, cutoff, *, exact, allowed=None):
        if self.file.closed:
            raise ValueError("Reader is closed")
        if self.origins is None:
            raise ValueError("World queries require viewport origins")
        x, y = index(x), index(y)
        n, h, w = self.shape
        rows, cols = self.layout
        h, w = h // rows, w // cols
        origins = self.origins.reshape(n, rows, cols, 2)
        hit = _visible(origins, h, w, x, y, cutoff, exact, allowed)
        if hit is None:
            return None
        turn, mask = hit
        return turn, _labels(self._frame(turn), origins[turn], mask, h, w, x, y)

    def _observation(self, x, y, at_or_before, *, exact):
        if self.layout != (1, 1):
            raise ValueError("Select a view or use reports_at for multiple observers")
        return self.view(0, 0)._observation(x, y, at_or_before, exact=exact)

    def recall(self, turn):
        return self._frame(turn).copy()

    def _frame(self, turn):
        if not 0 <= turn < len(self):
            raise IndexError(turn)
        if self.file.closed:
            raise ValueError("Reader is closed")
        block, offset = divmod(turn, self.interval)
        if block != self.block:
            start, v, s, digest = self.entries[block]
            if self._read_at is None:
                self.file.seek(start)
                video, side = self.file.read(v), self.file.read(s)
            else:
                payload = self._read_at(start, v + s)
                if not isinstance(payload, bytes) or len(payload) != v + s:
                    raise ValueError("Expected an exact grid byte range")
                video, side = payload[:v], payload[v:]
            count = min(self.interval, len(self) - block * self.interval)
            shape = (count, *self.shape[1:])
            origins = (
                None
                if self.origins is None
                else self.origins[block * self.interval : block * self.interval + count]
            )
            frames = _unpack(video, side, shape, self.codec, origins)
            if _frame_digest(frames, self.codec) != digest:
                raise ValueError(f"Grid verification failed for block {block}")
            self.cached = frames
            self.block = block
            self.decoded_frames += count
        return self.cached[offset]

    def close(self):
        self.file.close()
        self.cached = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class GridView:
    """One zero-based tile of a recorded grid. The parent owns the file."""

    def __init__(self, reader, row, column):
        r, c = index(row), index(column)
        rows, cols = reader.layout
        if not (0 <= r < rows and 0 <= c < cols):
            raise IndexError((r, c))
        self.reader = reader
        n, h, w = reader.shape
        h, w = h // rows, w // cols
        self.shape = (n, h, w)
        self.tile = np.s_[r * h : (r + 1) * h, c * w : (c + 1) * w]
        self.origins = reader.origins
        if self.origins is not None and self.origins.ndim == 4:
            self.origins = self.origins[:, r, c]

    def __len__(self):
        return len(self.reader)

    def _frame(self, turn):
        return self.reader._frame(turn)[self.tile]

    def recall(self, turn):
        return self._frame(turn).copy()

    def observed_at(self, x, y, turn):
        return self._observation(x, y, index(turn), exact=True)

    def last_seen(self, x, y, *, at_or_before=None):
        return self._observation(x, y, at_or_before, exact=False)

    def _observation(self, x, y, at_or_before, *, exact):
        if self.reader.file.closed:
            raise ValueError("Reader is closed")
        if self.origins is None:
            raise ValueError("World queries require viewport origins")
        x, y = index(x), index(y)
        _, h, w = self.shape
        hit = _visible(self.origins[:, None, None, :], h, w, x, y, at_or_before, exact)
        if hit is None:
            return None
        turn, _ = hit
        left, top = map(int, self.origins[turn])
        return turn, int(self._frame(turn)[y - top, x - left])


def _labels(frame, origins, mask, h, w, x, y):
    reports = {}
    for r, c in zip(*np.nonzero(mask), strict=True):
        left, top = map(int, origins[r, c])
        reports[int(r), int(c)] = int(frame[r * h + y - top, c * w + x - left])
    return reports


def _visible(origins, h, w, x, y, cutoff, exact, allowed=None):
    """Search only the origin index, scanning up to 4096 camera positions at once."""
    n, rows, cols, _ = origins.shape
    end = n if cutoff is None else index(cutoff) + 1
    if not 0 < end <= n:
        raise IndexError(cutoff)
    if not (-(2**31) <= x < 2**31 - 1 + w and -(2**31) <= y < 2**31 - 1 + h):
        return None
    lower = end - 1 if exact else 0
    step = max(1, 4096 // (rows * cols))
    while end > lower:
        start = max(lower, end - step)
        coords = origins[start:end].astype(np.int64)
        left, top = coords[..., 0], coords[..., 1]
        mask = (left <= x) & (left > x - w) & (top <= y) & (top > y - h)
        if allowed is not None:
            # A private sighting must never displace an older visible one.
            mask &= allowed
        hits = np.flatnonzero(mask.any(axis=(1, 2)))
        if hits.size:
            i = int(hits[-1])
            return start + i, mask[i]
        end = start
    return None
