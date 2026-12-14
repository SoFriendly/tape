"""Append independently verified grid blocks and follow committed turns."""

import sqlite3
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from hashlib import sha256
from operator import index
from pathlib import Path
from struct import pack
from sys import getsizeof

import numpy as np

from . import grid_prefixes, observed_map, terrain
from .grid import (
    _LIMIT,
    _MOTION,
    _expand,
    _frame_digest,
    _labels,
    _recover,
    _repair_picture,
    _split_sparse,
    _unpack,
    _verified,
    _visible,
)
from .point_index import PointIndex
from .vt_native import LiveEncoder

_APPLICATION = 0x54475331  # TGS1
_JOURNAL = 0x54474A31  # TGJ1


def _settings(h, w, rows, cols, codec):
    if (
        any(type(i) is not int or i <= 0 for i in (h, w, rows, cols))
        or h % 64
        or w % 64
        or h % rows
        or w % cols
        or (codec in _MOTION and max(h, w) > 8192)
        or h * w > _LIMIT
        or codec
        not in (
            *_MOTION,
            "aligned",
            "xor",
            "steps",
            "sparse-steps",
            "mask-steps",
            "zstd",
            *terrain.CODECS,
            *observed_map.CODECS,
        )
    ):
        raise ValueError("Invalid grid dimensions, layout or codec")
    return h, w, rows, cols, codec


def _checksum(settings, start, n, coords, digest):
    check = sha256(pack("<4IQI", *settings[:4], start, n))
    check.update(settings[-1].encode())
    check.update(coords)
    check.update(digest)
    return check.digest()


def _create_grid(db, settings, *, journal=False):
    table = "grid_blocks" if journal else "blocks"
    db.execute("CREATE TABLE grid_info(h,w,rows,cols,codec)")
    db.execute("INSERT INTO grid_info VALUES(?,?,?,?,?)", settings)
    db.execute(
        f"CREATE TABLE {table}(start INTEGER PRIMARY KEY,n,coords,digest,checksum)"
    )
    if settings[-1] in grid_prefixes.CODECS:
        grid_prefixes.create(db)
    db.execute("CREATE TABLE payload(start INTEGER PRIMARY KEY,video,side)")
    db.execute(f"PRAGMA application_id={_JOURNAL if journal else _APPLICATION}")


def _encode(
    settings, encoder, start, frames, origins, *, reuse=None, shared=False, worker=None
):
    shape, layout, codec = settings[:2], settings[2:4], settings[-1]
    # A single camera image is already contiguous in the common recording path.
    if (
        isinstance(frames, (list, tuple))
        and len(frames) == 1
        and isinstance(frames[0], np.ndarray)
    ):
        frames = np.asarray(frames[0])[None]
    else:
        frames = np.asarray(frames)
    origins = np.asarray(origins)
    if (
        frames.ndim != 3
        or frames.shape[1:] != shape
        or not 1 <= len(frames) <= 64
        or frames.size > _LIMIT
        or frames.dtype.kind not in "iu"
        or (
            frames.dtype != np.uint8
            and (int(frames.min()) < 0 or int(frames.max()) > 255)
        )
    ):
        raise ValueError("Expected 1 to 64 grids of byte labels")
    n = len(frames)
    if (
        origins.shape != (n, *layout, 2)
        or origins.dtype.kind not in "iu"
        or (
            origins.dtype.itemsize >= 4
            and (int(origins.min()) < -(2**31) or int(origins.max()) >= 2**31)
        )
    ):
        raise ValueError("Expected signed 32-bit positions per turn and view")
    positions = origins.astype("<i4", copy=False)
    if shared and n > 1 and np.all(positions == positions[0]):
        coords = positions[0].tobytes()
    else:
        coords = positions.tobytes()
    frames = np.ascontiguousarray(frames, dtype=np.uint8)
    if reuse is not None:
        # Cache only previously committed, byte-verified single-frame sources.
        # The map has refreshed its SQLite data version under the write lock.
        cache = reuse._source_cache if n == 1 else None
        if cache is not None:
            key = (reuse._terrain.version, coords, frames.tobytes())
            hit = cache.get(key)
            if hit is not None:
                original, digest = hit
                checksum = _checksum(settings, start, n, coords, digest)
                return (start, n, coords, digest, checksum), (start, original, None)
        digest = _frame_digest(frames, codec)
        source = reuse.db.execute(
            "SELECT start FROM grid_blocks WHERE digest=? AND n=? AND coords=? ORDER BY start LIMIT 1",
            (digest, n, coords),
        ).fetchone()
        if source:
            old = reuse._frames(source[0], digest, positions)
            if not np.array_equal(old, frames):
                raise ValueError("Block reference mismatch")
            if cache is not None:
                if len(cache) >= 32:
                    cache.pop(next(iter(cache)))
                cache[key] = source[0], digest
            checksum = _checksum(settings, start, n, coords, digest)
            return (start, n, coords, digest, checksum), (start, source[0], None)
        if codec in terrain.CODECS + observed_map.CODECS:
            side = terrain.encode(reuse._terrain, frames, positions)
            checksum = _checksum(settings, start, n, coords, digest)
            return (start, n, coords, digest, checksum), (start, b"", side)
    if worker is not None:
        return worker.submit(
            _finish, settings, encoder, start, frames, positions, coords
        )
    return _finish(settings, encoder, start, frames, positions, coords)


def _finish(settings, encoder, start, frames, positions, coords):
    """Only compression and verification may run off the database thread."""
    n, codec = len(frames), settings[-1]
    ((video, side, digest),) = _verified(
        [0],
        frames,
        positions,
        n,
        codec,
        100,
        3,
        encoder,
    )
    checksum = _checksum(settings, start, n, coords, digest)
    return (start, n, coords, digest, checksum), (start, video, side)


def _links_digest(start, n, refs):
    return sha256(b"TREF" + pack("<QI", start, n) + refs).digest()


def _check_links(start, n, refs, digest):
    if (
        type(n) is not int
        or not 1 <= n <= 64
        or start < 0
        or not isinstance(refs, bytes)
        or len(refs) % n
        or not 1 <= len(refs) // n <= 8
        or _links_digest(start, n, refs) != digest
    ):
        raise OSError("Invalid grid reference list")


def _append_link(db, turn, source):
    """Extend only an adjacent list of references to original single frames."""
    previous = db.execute(
        "SELECT start,n,coords,digest,checksum FROM grid_blocks ORDER BY start DESC LIMIT 1"
    ).fetchone()
    if not previous or previous[0] + previous[1] != turn or not 0 <= source < turn:
        raise OSError("Invalid grid reference target")
    start, n, refs, digest, checksum = previous
    required = max(1, (source.bit_length() + 7) // 8)
    width = 0
    if digest is None and refs is not None:
        _check_links(start, n, refs, checksum)
        width = len(refs) // n
    if n < 64 and source < start and required <= width:
        refs += source.to_bytes(width, "little")
        db.execute(
            "UPDATE grid_blocks SET n=?,coords=?,checksum=? WHERE start=?",
            (n + 1, refs, _links_digest(start, n + 1, refs), start),
        )
    else:
        link = source.to_bytes(required, "little")
        db.execute(
            "INSERT INTO grid_blocks VALUES(?,?,?,NULL,?)",
            (turn, 1, link, _links_digest(turn, 1, link)),
        )


def _insert(db, table, block, *, compact=False, shared_codec=None, group_refs=False):
    index_row, payload = block
    if (
        group_refs
        and table == "grid_blocks"
        and index_row[1] == 1
        and type(payload[1]) is int
    ):
        _append_link(db, index_row[0], payload[1])
        return
    if compact and type(payload[1]) is int:
        # The checksum still covers this turn and the original coordinates and digest.
        start, n, _, _, checksum = index_row
        index_row = start, n, None, None, checksum
    db.execute(f"INSERT INTO {table} VALUES(?,?,?,?,?)", index_row)
    if shared_codec is not None:
        payload = grid_prefixes.share(db, shared_codec, payload)
    db.execute("INSERT INTO payload VALUES(?,?,?)", payload)


class _Store(AbstractContextManager):
    def __len__(self):
        row = self.db.execute(
            f"SELECT start+n FROM {self.table} ORDER BY start DESC LIMIT 1"
        ).fetchone()
        return row[0] if row else 0

    def _load(self):
        app = self.db.execute("PRAGMA application_id").fetchone()[0]
        self.table = "grid_blocks" if app == _JOURNAL else "blocks"
        if app not in (_APPLICATION, _JOURNAL):
            raise ValueError("Expected a TAPE grid stream")
        self.settings = _settings(
            *self.db.execute("SELECT * FROM grid_info").fetchone()
        )
        self.shape = self.settings[:2]
        self.layout = self.settings[2:4]
        self.codec = self.settings[-1]
        self.shared_codec = None
        if (
            self.codec in grid_prefixes.CODECS
            and self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='grid_prefixes'"
            ).fetchone()
        ):
            self.shared_codec = self.codec

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._points = None
        self._images = None
        self.db.close()


class GridStream(_Store):
    """Single producer. A successful append publishes all supplied turns together."""

    def __init__(self, path, shape, layout, *, codec="motion"):
        if codec in terrain.CODECS + observed_map.CODECS:
            raise ValueError("Use GridJournal with a terrain map")
        settings = _settings(*shape, *layout, codec)
        self.db = sqlite3.connect(path)
        self.encoder = None
        try:
            if (
                not self.db.execute("PRAGMA application_id").fetchone()[0]
                and not self.db.execute(
                    "SELECT 1 FROM sqlite_master LIMIT 1"
                ).fetchone()
            ):
                self.db.execute("PRAGMA journal_mode=WAL")
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    _create_grid(self.db, settings)
            self._load()
            if self.table != "blocks":
                raise ValueError("Use GridJournal to append to a combined recording")
            if self.settings != settings:
                raise ValueError("Stream configuration mismatch")
            self.next_turn = len(self)
            if codec in _MOTION:
                self.encoder = LiveEncoder(self.shape[1], self.shape[0], quality=100)
        except BaseException:
            self.close()
            raise

    def append(self, frames, origins):
        """Publish a block, returning its zero-based first turn."""
        if self.codec in _MOTION and self.encoder is None:
            raise ValueError("Closed stream")
        start = self.next_turn
        block = _encode(
            self.settings,
            self.encoder,
            start,
            frames,
            origins,
            shared=self.shared_codec is not None,
        )
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if len(self) != start:
                raise RuntimeError("Another producer advanced this stream")
            _insert(self.db, self.table, block, shared_codec=self.shared_codec)
        self.next_turn += block[0][1]
        return start

    def close(self):
        if self.encoder is not None:
            self.encoder.close()
            self.encoder = None
        super().close()


class _GridView(_Store):
    """Read-only follower with one decoded block cached. Serialize shared access."""

    def __init__(self, db):
        self.db = db
        self._load()
        self._terrain = (
            terrain.load(db, self.codec) if self.codec in terrain.CODECS else None
        )
        if self.codec in observed_map.CODECS:
            self._terrain = observed_map.open_map(db, self.codec)
        self.cached = None
        self._source_cache = None
        self.decoded_frames = 0
        self._recent = OrderedDict()
        self._recent_limit = 0
        self._images = None
        self._points = None

    def clear_points(self):
        self._points = None

    def warm_points(self, *, max_bytes=64 << 20):
        """Index a verified prefix for exact point queries. Return retained index bytes."""
        if self._terrain is None:
            raise ValueError("Point indexing requires an observed or supplied map")
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("Expected a positive point index budget")
        points = self._points or PointIndex(self.shape, self.layout)
        total = len(self)
        try:
            if points.size_bytes() > max_bytes:
                raise MemoryError("Point index exceeds budget")
            while points.length < total:
                start, source, digest, positions, _ = next(
                    self._blocks(points.length + 1)
                )
                if start != points.length or start + len(positions) > total:
                    raise OSError("Noncontiguous point index")
                frames = self._frames(source, digest, positions)
                points.append(self._terrain, frames, positions)
                if points.size_bytes() > max_bytes:
                    raise MemoryError("Point index exceeds budget")
        except BaseException:
            self.clear_points()
            raise
        self._points = points
        return points.size_bytes()

    def observed_at(self, x, y, turn):
        return self._observation(x, y, index(turn), exact=True)

    def last_seen(self, x, y, *, at_or_before=None):
        return self._observation(x, y, at_or_before, exact=False)

    def _observation(self, x, y, cutoff, *, exact):
        if self.layout != (1, 1):
            raise ValueError("Use reports_at or last_reports for multiple observers")
        if exact and self._points is not None and 0 <= cutoff < self._points.length:
            return self._points.single(self._terrain, index(x), index(y), cutoff)
        hit = self._reports(x, y, cutoff, exact=exact)
        if hit is None:
            return None
        turn, reports = hit
        return turn, reports[0, 0]

    def reports_at(self, x, y, turn):
        hit = self._reports(x, y, index(turn), exact=True)
        return {} if hit is None else hit[1]

    def last_reports(self, x, y, *, at_or_before=None):
        return self._reports(x, y, at_or_before, exact=False)

    def cache_single_frames(self, limit):
        """Keep up to limit verified one-frame source blocks across lookups."""
        if type(limit) is not int or limit < 0:
            raise ValueError("Expected a nonnegative frame count")
        self._recent_limit = limit
        self._recent.clear()
        self.cached = self.frames = None

    def clear_frames(self):
        self._images = None
        self._recent.clear()
        self.cached = self.frames = None

    def _link_source(self, target):
        row = self.db.execute(
            "SELECT coords,digest,checksum FROM grid_blocks WHERE start=? AND n=1",
            (target,),
        ).fetchone()
        if (
            not row
            or not isinstance(row[0], bytes)
            or not isinstance(row[1], bytes)
            or _checksum(self.settings, target, 1, row[0], row[1]) != row[2]
        ):
            raise OSError("Invalid grid source")
        return row

    def _warm_links(self, images, total):
        """Expand one checksummed group from already verified single-frame images."""
        first = len(images)
        start, n, refs, checksum = self.db.execute(
            "SELECT start,n,coords,checksum FROM grid_blocks WHERE start<=? ORDER BY start DESC LIMIT 1",
            (first,),
        ).fetchone()
        _check_links(start, n, refs, checksum)
        if start + n <= first:
            raise OSError("Missing grid reference")
        width = len(refs) // n
        # Keep this validation set local to a single group (at most 64 sources).
        checked = set()
        for turn in range(first, min(total, start + n)):
            pos = (turn - start) * width
            target = int.from_bytes(refs[pos : pos + width], "little")
            if target >= start:
                raise OSError("Forward grid reference")
            if target not in checked:
                _, digest, _ = self._link_source(target)
                image = np.frombuffer(images[target], np.uint8).reshape(1, *self.shape)
                if _frame_digest(image, self.codec) != digest:
                    raise OSError("Invalid cached grid source")
                checked.add(target)
            images.append(images[target])

    def warm_frames(self, *, max_bytes=64 << 20):
        """Cache a verified prefix, retaining identical images once across turns."""
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("Expected a positive frame cache budget")
        images = self._images if self._images is not None else []
        total = len(self)
        try:
            unique = {image: image for image in images}
            retained = sum(map(getsizeof, unique))
            if retained + getsizeof(images) > max_bytes:
                raise MemoryError("Frame cache exceeds budget")
            while len(images) < total:
                start, source, digest, positions, _ = next(
                    self._blocks(len(images) + 1)
                )
                if start != len(images) or start + len(positions) > total:
                    raise OSError("Noncontiguous frame cache")
                if source != start:
                    self._warm_links(images, total)
                    if retained + getsizeof(images) > max_bytes:
                        raise MemoryError("Frame cache exceeds budget")
                    continue
                for frame in self._frames(source, digest, positions):
                    image = frame.tobytes()
                    if image not in unique:
                        unique[image] = image
                        retained += getsizeof(image)
                    images.append(unique[image])
                    if retained + getsizeof(images) > max_bytes:
                        raise MemoryError("Frame cache exceeds budget")
        except BaseException:
            self.clear_frames()
            raise
        self._images = images
        return retained + getsizeof(images)

    def frame_bytes(self, turn):
        """Immutable row-major labels from one committed frame."""
        turn = index(turn)
        if self._images is not None and 0 <= turn < len(self._images):
            return self._images[turn]
        return self._read_frame(turn).tobytes()

    def recall(self, turn):
        """Return a private copy of the composite frame for one committed turn."""
        turn = index(turn)
        if self._images is not None and 0 <= turn < len(self._images):
            return (
                np.frombuffer(self._images[turn], np.uint8).reshape(self.shape).copy()
            )
        return self._read_frame(turn).copy()

    def _read_frame(self, turn):
        if not 0 <= turn < len(self):
            raise IndexError(turn)
        _, source, digest, positions, offset = next(self._blocks(turn + 1))
        return self._frames(source, digest, positions)[offset]

    def _blocks(self, end):
        sql = f"SELECT start,n,coords,digest,checksum FROM {self.table} WHERE start<? ORDER BY start DESC"
        for start, n, coords, digest, checksum in self.db.execute(sql, (end,)):
            if digest is None and coords is not None and self.table == "grid_blocks":
                _check_links(start, n, coords, checksum)
                if start + n < end:
                    raise OSError("Missing grid reference")
                width = len(coords) // n
                for turn in range(end - 1, start - 1, -1):
                    pos = (turn - start) * width
                    target = int.from_bytes(coords[pos : pos + width], "little")
                    if target >= start:
                        raise OSError("Forward grid reference")
                    row = self._link_source(target)
                    positions = np.frombuffer(row[0], dtype="<i4").reshape(
                        1, *self.layout, 2
                    )
                    yield turn, target, row[1], positions, 0
                end = start
                continue
            if digest is None and coords is None and self.table == "grid_blocks":
                source = self.db.execute(
                    """SELECT b.coords,b.digest FROM payload p
                       JOIN grid_blocks b ON b.start=p.video
                       WHERE p.start=? AND typeof(p.video)='integer' AND p.side IS NULL
                       AND b.start>=0 AND b.start<p.start AND b.n=?""",
                    (start, n),
                ).fetchone()
                if source is None:
                    raise OSError("Missing grid block reference")
                coords, digest = source
            if (
                not isinstance(coords, bytes)
                or not isinstance(digest, bytes)
                or _checksum(self.settings, start, n, coords, digest) != checksum
                or not 1 <= n <= 64
                or n * self.shape[0] * self.shape[1] > _LIMIT
                or start + n < end
            ):
                raise OSError("Invalid grid index")
            if self.shared_codec and len(coords) == 8 * self.layout[0] * self.layout[1]:
                coords = coords * n
            positions = np.frombuffer(coords, dtype="<i4").reshape(n, *self.layout, 2)
            yield start, start, digest, positions, end - start - 1
            end = start
        if end:
            raise OSError("Missing grid index")

    def _scan_frames(self, lo, hi):
        """Read the next group on the media engine while verifying the last."""
        if self._images is not None and hi <= len(self._images):
            for turn in range(hi - 1, lo - 1, -1):
                yield (
                    turn,
                    np.frombuffer(self._images[turn], np.uint8).reshape(1, *self.shape),
                )
            return
        if self.codec not in ("sparse-motion", "mask-motion"):
            for start, source, digest, positions, _ in self._blocks(hi):
                yield start, self._frames(source, digest, positions)
                if start <= lo:
                    break
            return
        pending = None
        with ThreadPoolExecutor(max_workers=1) as pool:
            for group, fallback in self._picture_groups(lo, hi):
                job = None
                if group:
                    video = b"".join(item[0] for item in group)
                    job = pool.submit(
                        _recover, video, (len(group), *self.shape), "motion"
                    )
                if pending is not None:
                    yield from self._verify_group(*pending)
                if fallback is not None:
                    start, source, digest, positions = fallback
                    yield start, self._frames(source, digest, positions)
                pending = (group, job) if job is not None else None
            if pending is not None:
                yield from self._verify_group(*pending)

    def _verify_group(self, group, job):
        pictures = job.result()
        for i, (_, start, n, indices, repairs, digest) in enumerate(group):
            packed = _repair_picture(pictures[i : i + 1], repairs)
            frames = _expand(packed, indices, (n, *self.shape))
            if _frame_digest(frames, self.codec) != digest:
                raise OSError("Invalid grid block")
            self.decoded_frames += n
            yield start, frames

    def _picture_groups(self, lo, hi):
        """Collect consecutive single-picture blocks, newest first."""
        group = []
        size = 0
        for start, source, digest, positions, _ in self._blocks(hi):
            n = len(positions)
            packed = None
            if source == start:
                row = self.db.execute(
                    "SELECT video,side FROM payload WHERE start=?", (source,)
                ).fetchone()
                if row and isinstance(row[0], bytes):
                    video, side = (
                        grid_prefixes.restore(self.db, *row)
                        if self.shared_codec
                        else row
                    )
                    indices, shape, repairs = _split_sparse(side, (n, *self.shape))
                    if indices is not None and shape[0] == 1:
                        packed = (video, start, n, indices, repairs, digest)
            if packed is None:
                if group:
                    yield group, None
                    group = []
                    size = 0
                yield None, (start, source, digest, positions)
            else:
                group.append(packed)
                size += (
                    self.shape[0] * self.shape[1]
                    + len(video)
                    + len(repairs)
                    + indices.nbytes
                )
                if len(group) == 16 or size >= 1 << 20:
                    yield group, None
                    group = []
                    size = 0
            if start <= lo:
                break
        if group:
            yield group, None

    def _reports(self, x, y, cutoff, *, exact, allowed=None):
        x, y = index(x), index(y)
        if (
            exact
            and self._points is not None
            and cutoff is not None
            and 0 <= index(cutoff) < self._points.length
        ):
            return self._points.reports(self._terrain, x, y, index(cutoff), allowed)
        total = len(self)
        if cutoff is None and not total:
            return None
        end = total if cutoff is None else index(cutoff) + 1
        if not 0 < end <= total:
            raise IndexError(cutoff)
        h, w = (a // b for a, b in zip(self.shape, self.layout, strict=True))
        for start, source, digest, positions, offset in self._blocks(end):
            hit = _visible(positions, h, w, x, y, offset, exact, allowed)
            if hit is not None:
                t, mask = hit
                frames = self._frames(source, digest, positions)
                return start + t, _labels(frames[t], positions[t], mask, h, w, x, y)
            if exact:
                return None
        return None

    def _frames(self, start, digest, positions):
        if self.cached == (start, digest):
            return self.frames
        query = "SELECT video,side FROM payload WHERE start=?"
        row = self.db.execute(query, (start,)).fetchone()
        if row is None:
            raise OSError("Missing grid block")
        if type(row[0]) is int and self.table == "grid_blocks":
            if not 0 <= row[0] < start or row[1] is not None:
                raise OSError("Invalid grid block reference")
            start = row[0]
            if self.cached == (start, digest):
                return self.frames
            row = None
        n = len(positions)
        if self._recent_limit and n == 1 and (start, digest) in self._recent:
            self._recent.move_to_end((start, digest))
            self.cached = (start, digest)
            self.frames = self._recent[start, digest]
            return self.frames
        if row is None:
            row = self.db.execute(query, (start,)).fetchone()
        if row is None or not isinstance(row[0], bytes):
            raise OSError("Missing grid block")
        if self.shared_codec:
            row = grid_prefixes.restore(self.db, *row)
        if self.codec in observed_map.CODECS:
            self._terrain.refresh()
        if self._terrain is not None:
            frames = terrain.decode(self._terrain, row[1], (n, *self.shape), positions)
        else:
            frames = _unpack(*row, (n, *self.shape), self.codec, positions)
        if _frame_digest(frames, self.codec) != digest:
            raise OSError("Invalid grid block")
        frames.flags.writeable = False
        self.frames = frames
        self.cached = (start, digest)
        self.decoded_frames += n
        if self._recent_limit and n == 1:
            if len(self._recent) >= self._recent_limit:
                self._recent.popitem(last=False)
            self._recent[start, digest] = frames
        return frames


class GridFollower(_GridView):
    """Independent read-only connection to a grid stream or grid journal."""

    def __init__(self, path):
        db = sqlite3.connect(
            Path(path).resolve().as_uri() + "?mode=ro",
            uri=True,
            check_same_thread=False,
        )
        try:
            super().__init__(db)
        except BaseException:
            db.close()
            raise
