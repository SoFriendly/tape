"""One ordered stream, with a single writer for the hardware encoder."""

import hashlib
import json
import math
import sqlite3
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from struct import Struct

import numpy as np
import zstandard as zstd
from PIL import Image

from .stream import _rgb
from .vt_native import LiveEncoder, pack_ycbcr, vt_decode_color, vt_decode_color_at

W, H = 256, 128
VIEW = (960, 576)
CAPACITY = W * H // 8
PAGE = 64
_PACKED = ("packed", "splice")
_VIDEO = ("hevc", *_PACKED)
_SPLICE = Struct("<HHH")
# HEVC uses Annex B start codes, so the RGB signature is disjoint.
_RGB_XOR = b"TRX1"
_RGB_DIRECT = b"TRD1"
_RGB_HEADERS = (_RGB_XOR, _RGB_DIRECT)
_FRAME_BYTES = VIEW[0] * VIEW[1] * 3


def _encode_rgb(images, xor):
    frames = np.empty((len(images), _FRAME_BYTES), np.uint8)
    for i, image in enumerate(images):
        frames[i] = np.frombuffer(image.tobytes(), np.uint8)
    if xor:
        for i in range(len(images) - 1, 0, -1):
            frames[i] ^= frames[i - 1]
    header = _RGB_XOR if xor else _RGB_DIRECT
    return header + zstd.ZstdCompressor(level=3, write_checksum=True).compress(frames)


def _decode_rgb(data, n):
    if not 1 <= n <= 64 or not data.startswith(_RGB_HEADERS):
        raise ValueError("Invalid RGB clip")
    payload = data[len(_RGB_XOR) :]
    if zstd.frame_content_size(payload) != n * _FRAME_BYTES:
        raise ValueError("Incorrect RGB clip length")
    raw = zstd.ZstdDecompressor().decompress(payload, allow_extra_data=False)
    return np.frombuffer(raw, np.uint8).reshape(n, _FRAME_BYTES)


_REGION = Struct("<4s4HI")
_REGION_MAGIC = b"TRP1"
_FULL = (0, 0, *VIEW)


def _box(bounds):
    if (
        not isinstance(bounds, (tuple, list))
        or len(bounds) != 4
        or any(type(x) is not int for x in bounds)
        or not 0 <= bounds[0] < bounds[2] <= VIEW[0]
        or not 0 <= bounds[1] < bounds[3] <= VIEW[1]
    ):
        raise ValueError("Expected a nonempty box inside the image")
    return tuple(bounds)


def _rgb_box(frame, box):
    if box == _FULL:
        return _rgb(frame)
    # Align to 4:2:0 chroma cells. One extra cell on each side preserves
    # the neighbours used by Pillow's bilinear upsampling at the boundary.
    left, top, right, bottom = box
    w, h = VIEW
    x, y = max(0, (left & ~1) - 2), max(0, (top & ~1) - 2)
    r, b = min(w, (right + 3) & ~1), min(h, (bottom + 3) & ~1)
    region = np.concatenate((frame[y:b, x:r], frame[h+y//2:h+b//2, x:r]))
    return _rgb(region).crop((left-x, top-y, right-x, bottom-y))


def _mask_region(image, box, regions):
    regions.extend(image.crop(box).tobytes())
    # Images are private RGB copies. Avoid encoding the patch twice.
    image.paste(image.getpixel(box[:2]), box)


def _region_prefix(regions, box):
    if not box:
        return b""
    raw = zstd.ZstdCompressor(level=3, write_checksum=True).compress(regions)
    return _REGION.pack(_REGION_MAGIC, *box, len(raw)) + raw


def _pack_view(image, frame):
    pack_ycbcr(image.convert("YCbCr").tobytes(), frame)


def _pack_views(images, n, box):
    w, h = VIEW
    frames = np.empty((n, h * 3 // 2, w), np.uint16)
    regions = bytearray()
    if n < 4:
        for frame, image in zip(frames, images, strict=True):
            if box:
                _mask_region(image, box, regions)
            _pack_view(image, frame)
        return frames, _region_prefix(regions, box)

    # Collect protected pixels in order. Only workers writing disjoint
    # frames run concurrently, and the encoder still receives a whole clip.
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = []
        for frame, image in zip(frames, images, strict=True):
            if box:
                _mask_region(image, box, regions)
            jobs.append(pool.submit(_pack_view, image, frame))
        prefix = _region_prefix(regions, box)
        for job in jobs:
            job.result()
    return frames, prefix


def _encode_clip(video, pictures, box):
    images = (Image.frombytes("RGB", VIEW, raw) for _, raw in pictures)
    frames, prefix = _pack_views(images, len(pictures), box)
    return [row[0] for row in pictures], prefix + video.encode(frames)


def _region(data, n, pos):
    if len(data) < _REGION.size:
        raise ValueError("Truncated RGB region")
    _, x, y, r, b, length = _REGION.unpack_from(data)
    box = _box((x, y, r, b))
    end = _REGION.size + length
    if not length or end >= len(data):
        raise ValueError("Missing picture stream")
    packed = data[_REGION.size : end]
    size = (r - x) * (b - y) * 3
    if zstd.frame_content_size(packed) != n * size:
        raise ValueError("Incorrect RGB region length")
    raw = zstd.ZstdDecompressor().decompress(packed, allow_extra_data=False)
    image = Image.frombytes("RGB", (r - x, b - y), raw[pos * size : (pos + 1) * size])
    return box, image, data[end:]


def _tag(tag):
    if not isinstance(tag, str) or not 1 <= len(tag.strip()) <= 100:
        raise ValueError("Expected a nonempty concept of at most 100 characters")
    return tag.strip().casefold()


def _number(n):
    if type(n) is not int or not 0 <= n < 2**63:
        raise ValueError("Expected a nonnegative 63-bit integer")
    return n


def _decode(data, n):
    frames = vt_decode_color(data, width=W, height=H, expected_frames=n)
    return np.packbits(frames[:, :H] >= 512, axis=2).reshape(n, -1)


def _decode_packed(data, count):
    if not 1 <= count <= 64:
        raise RuntimeError("Invalid packed frame count")
    frames = vt_decode_color(data, width=PAGE, height=PAGE, expected_frames=count)
    # The low eight bits of 512 + byte carry the original byte.
    return frames[:, :PAGE].astype(np.uint8).reshape(-1)


def _edges(previous, raw):
    """Longest shared prefix and nonoverlapping suffix in bytes."""
    n = min(len(previous), len(raw))
    if not n:
        return 0, 0
    # Compare several thousand bytes at once. The lowest set bit of
    # the XOR locates the first mismatch in the selected byte order.
    diff = int.from_bytes(previous[:n], "little") ^ int.from_bytes(raw[:n], "little")
    if not diff:
        return n, 0
    prefix = ((diff & -diff).bit_length() - 1) // 8
    n -= prefix
    diff = int.from_bytes(previous[-n:], "big") ^ int.from_bytes(raw[-n:], "big")
    suffix = ((diff & -diff).bit_length() - 1) // 8 if diff else n
    return prefix, suffix


def _splice(rows):
    directory = bytearray([len(rows)])
    literals = bytearray()
    previous = b""
    for _, raw, _ in rows:
        prefix, suffix = _edges(previous, raw)
        middle = raw[prefix : len(raw) - suffix]
        directory.extend(_SPLICE.pack(prefix, len(middle), suffix))
        literals.extend(middle)
        previous = raw
    return bytes(directory), bytes(literals)


def _decode_splice(data, count):
    if not data or not 1 <= data[0] <= 64:
        raise RuntimeError("Invalid splice count")
    start = 1 + data[0] * _SPLICE.size
    if start >= len(data):
        raise RuntimeError("Truncated splice directory")
    literal = _decode_packed(data[start:], count).tobytes()
    pos = 0
    output = bytearray()
    prev = b""
    for prefix, size, suffix in _SPLICE.iter_unpack(data[1:start]):
        if (
            prefix + suffix > len(prev)
            or not 1 <= prefix + size + suffix <= CAPACITY
            or pos + size > len(literal)
        ):
            raise RuntimeError("Invalid splice bounds")
        prev = prev[:prefix] + literal[pos : pos + size] + prev[len(prev) - suffix :]
        output.extend(prev)
        pos += size
    if not len(literal) - PAGE**2 < pos <= len(literal):
        raise RuntimeError("Invalid splice frame count")
    return np.frombuffer(output, dtype=np.uint8)


def _pack_segment(encoder, rows, codec):
    # One independent bitstream per batch. Records can span frame boundaries.
    header = b""
    if codec == "splice":
        header, payload = _splice(rows)
        if len(header) + len(payload) >= sum(len(row[1]) for row in rows):
            header = b""
            codec = "packed"
    if codec == "packed":
        payload = b"".join(row[1] for row in rows)
    count = (len(payload) + PAGE**2 - 1) // PAGE**2
    frames = np.full((count, PAGE * 3 // 2, PAGE), 512, dtype=np.uint16)
    frames[:, :PAGE].flat[: len(payload)] = 512 + np.frombuffer(
        payload, np.uint8
    ).astype(np.uint16)
    data = header + encoder.encode(frames)
    decoded = _decode_splice(data, count) if header else _decode_packed(data, count)
    offset = 0
    updates = []
    for key, raw, digest in rows:
        view = decoded[offset : offset + len(raw)]
        fix = _repair(raw, view)
        _restore(view, len(raw), fix, digest)
        updates.append((rows[-1][0], offset, fix, key))
        offset += len(raw)
    return data, count, updates, codec


def _repair(raw, decoded):
    diff = np.bitwise_xor(np.frombuffer(raw, np.uint8), decoded[: len(raw)])
    return zlib.compress(diff.tobytes()) if diff.any() else b""


def _restore(decoded, size, fix, digest):
    arr = decoded[:size]
    if fix:
        arr = np.bitwise_xor(arr, np.frombuffer(zlib.decompress(fix), np.uint8))
    raw = arr.tobytes()
    _verify(raw, digest)
    return raw


def _unpack_zstd(data, n):
    limit = n * (CAPACITY + 1)
    if not 1 <= n <= 64 or not 0 < zstd.frame_content_size(data) <= limit:
        raise RuntimeError("Invalid segment size")
    values = (
        zstd.ZstdDecompressor().decompress(data, max_output_size=limit).split(b"\n")
    )
    if len(values) != n:
        raise RuntimeError("Invalid segment count")
    return values


def _verify(raw, digest):
    if hashlib.sha256(raw).digest() != digest:
        raise RuntimeError("Memory checksum failed")


class LossyPictureError(ValueError):
    """The requested observation exists only in lossy form."""


class LiveTape:
    """Single process owns each file. In-memory by default. Times are Unix milliseconds."""

    def __init__(
        self,
        path=":memory:",
        *,
        batch_size=8,
        max_delay=0.1,
        max_segments=128,
        codec="hevc",
        exact_box=None,
    ):
        if (
            not 1 <= _number(batch_size) <= 64
            or not math.isfinite(max_delay)
            or not 0 < max_delay <= 3600
            or (max_segments is not None and not _number(max_segments))
        ):
            raise ValueError("Invalid stream settings")
        if codec not in (*_VIDEO, "zstd", "hybrid"):
            raise ValueError("Expected hevc, packed, splice, hybrid or zstd")
        if exact_box is not None:
            exact_box = _box(exact_box)
            if codec not in ("hybrid", "zstd") or exact_box == _FULL:
                raise ValueError(
                    "Use a partial exact region with a hybrid or zstd store"
                )
        self.codec = codec
        self.video_batches = 0
        self.batch = batch_size
        self.delay = max_delay
        self.keep = max_segments
        self.cv = threading.Condition()
        self._video_lock = threading.Lock()
        self.closed = False
        self.error = None
        self.target = self.batches = 0
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        # Reclaim overflow pages after staging RGB pictures on new hybrid stores.
        if (
            codec == "hybrid"
            and self.db.execute("PRAGMA page_count").fetchone()[0] == 0
        ):
            self.db.execute("PRAGMA auto_vacuum=FULL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS stream_identity(singleton INTEGER PRIMARY KEY, name TEXT NOT NULL);
        INSERT OR IGNORE INTO stream_identity VALUES(1,hex(randomblob(16)));
        CREATE TABLE IF NOT EXISTS segments(id INTEGER PRIMARY KEY, data BLOB, count INTEGER);
        CREATE TABLE IF NOT EXISTS memories(
          id INTEGER PRIMARY KEY AUTOINCREMENT, time_ms INTEGER, agent TEXT, raw BLOB,
          size INTEGER, digest BLOB, segment INTEGER, frame INTEGER, fix BLOB);
        CREATE TABLE IF NOT EXISTS tags(topic INTEGER, memory INTEGER, stamp INTEGER, PRIMARY KEY(topic,memory)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS staging(id INTEGER PRIMARY KEY, value BLOB, rgb BLOB);
        CREATE TABLE IF NOT EXISTS clips(id INTEGER PRIMARY KEY, data BLOB, count INTEGER, digest BLOB);
        CREATE TABLE IF NOT EXISTS pictures(id INTEGER PRIMARY KEY, clip INTEGER, position INTEGER);
        CREATE INDEX IF NOT EXISTS by_memory ON tags(memory);
        CREATE INDEX IF NOT EXISTS by_time ON memories(time_ms,id);
        CREATE INDEX IF NOT EXISTS pending ON memories(id) WHERE segment IS NULL;
        """)
        self.stream_id = self.db.execute(
            "SELECT name FROM stream_identity WHERE singleton=1"
        ).fetchone()[0]
        # Earlier databases only stored HEVC. Preserve the codec of each segment.
        if "codec" not in {
            r["name"] for r in self.db.execute("PRAGMA table_info(segments)")
        }:
            self.db.execute(
                "ALTER TABLE segments ADD COLUMN codec TEXT NOT NULL DEFAULT 'hevc'"
            )
        # Keep the original text index on existing databases. New streams
        # store a small integer in all three indexes for each tag assignment.
        columns = {r["name"] for r in self.db.execute("PRAGMA table_info(tags)")}
        self._interned = "topic" in columns
        if self._interned:
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS tag_names(id INTEGER PRIMARY KEY, concept TEXT NOT NULL UNIQUE);
            CREATE INDEX IF NOT EXISTS tag_time ON tags(topic,stamp,memory);
            CREATE TRIGGER IF NOT EXISTS prune_tag AFTER DELETE ON tags BEGIN
                DELETE FROM tag_names WHERE id=OLD.topic
                AND NOT EXISTS(SELECT 1 FROM tags WHERE topic=OLD.topic);
            END;
            CREATE TEMP VIEW tag_lookup AS
                SELECT n.concept,t.memory,t.stamp FROM tags t JOIN tag_names n ON n.id=t.topic;
            """)
        else:
            with self.db:
                if "stamp" not in columns:
                    self.db.execute("ALTER TABLE tags ADD COLUMN stamp INTEGER")
                    self.db.execute(
                        "UPDATE tags SET stamp=(SELECT time_ms FROM memories WHERE id=memory)"
                    )
                self.db.execute(
                    "CREATE INDEX IF NOT EXISTS tag_time ON tags(concept,stamp,memory)"
                )
                self.db.execute(
                    "CREATE TEMP VIEW tag_lookup AS SELECT concept,memory,stamp FROM tags"
                )
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO staging(id,value) SELECT id,raw FROM memories WHERE segment IS NULL"
            )
        if (
            codec != "hybrid"
            and self.db.execute(
                "SELECT 1 FROM staging WHERE rgb IS NOT NULL"
            ).fetchone()
        ):
            self.db.close()
            raise ValueError("Reopen with hybrid to recover pending pictures")
        self.exact_box = None
        if codec in ("hybrid", "zstd"):
            try:
                self.exact_box = self._configure_box(exact_box)
            except Exception:
                self.db.close()
                raise
        self.last, self.pending = self.db.execute(
            "SELECT coalesce(max(id),0),count(*) FILTER(WHERE segment IS NULL) FROM memories"
        ).fetchone()
        self._labels_through = {}
        self.done = self.last - self.pending
        self.deadline = time.monotonic()
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.ready = threading.Event()
        self.worker.start()
        self.ready.wait()
        if self.error:
            self.close()

    def _configure_box(self, requested):
        # Keep the choice across restart, even if the writer crashed before sealing.
        if self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='exact_region'"
        ).fetchone():
            row = self.db.execute(
                "SELECT x,y,r,b FROM exact_region WHERE id=1"
            ).fetchone()
            if not row:
                raise ValueError("Missing exact region")
            saved = _box(tuple(row))
            if requested is not None and requested != saved:
                raise ValueError("Store already has a different exact region")
            return saved
        if requested:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute(
                    "CREATE TABLE exact_region(id INTEGER PRIMARY KEY CHECK(id=1),x INTEGER,y INTEGER,r INTEGER,b INTEGER)"
                )
                self.db.execute("INSERT INTO exact_region VALUES(1,?,?,?,?)", requested)
        return requested

    def _check(self):
        if self.error:
            raise RuntimeError("Stream writer failed") from self.error
        if self.closed:
            raise RuntimeError("Stream closed")

    def put(self, value, *, agent, concepts=(), time_ms=None, image=None):
        tags = self._validate_author(agent, concepts)
        return self._append([self._prepare(value, time_ms, image)], agent, tags)[0]

    def put_many(self, records, *, agent, concepts=(), record_concepts=None):
        """Atomically stage up to one batch of (time_ms, value) pairs in arrival order."""
        tags = self._validate_author(agent, concepts)
        prepared = []
        for stamp, value in records:
            if len(prepared) >= self.batch:
                raise ValueError("Too many records for one batch")
            prepared.append(self._prepare(value, stamp, None))
        if not prepared:
            raise ValueError("Expected at least one record")
        groups = None
        if record_concepts is not None:
            if not isinstance(record_concepts, (list, tuple)) or len(
                record_concepts
            ) != len(prepared):
                raise ValueError("Expected one concept list per record")
            groups = [
                tags | self._validate_author(agent, group) for group in record_concepts
            ]
            if any(len(group) > 32 for group in groups):
                raise ValueError("Too many concepts for a record")
        return self._append(prepared, agent, tags, groups)

    @staticmethod
    def _validate_author(agent, concepts):
        if (
            not isinstance(agent, str)
            or not 1 <= len(agent) <= 100
            or not isinstance(concepts, (tuple, list))
            or len(concepts) > 32
        ):
            raise ValueError("Invalid agent or concepts")
        return {_tag(t) for t in concepts}

    def _prepare(self, value, time_ms, image):
        if image is not None and (
            self.codec != "hybrid"
            or not isinstance(image, Image.Image)
            or image.size != VIEW
            or (self.exact_box and image.mode != "RGB")
        ):
            raise ValueError(
                "Expected a 960x576 image in hybrid mode (RGB for exact regions)"
            )
        stamp = _number(time.time_ns() // 1000000 if time_ms is None else time_ms)
        raw = json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        if len(raw) > CAPACITY or json.loads(raw) != value:
            raise ValueError(f"Expected JSON of at most {CAPACITY} UTF-8 bytes")
        return stamp, raw, image

    def _tag_ids(self, tags):
        # Resolve once per transaction. A rollback or eviction can release IDs.
        for tag in sorted(tags):
            row = self.db.execute(
                "SELECT id FROM tag_names WHERE concept=?", (tag,)
            ).fetchone()
            if row is None:
                yield self.db.execute(
                    "INSERT INTO tag_names(concept) VALUES(?)", (tag,)
                ).lastrowid
            else:
                yield row[0]

    def _insert(self, agent, tags, stamp, raw, digest):
        key = self.db.execute(
            "INSERT INTO memories(time_ms,agent,raw,size,digest) VALUES(?,?,?,?,?)",
            (stamp, agent, None, len(raw), digest),
        ).lastrowid
        self.db.executemany(
            "INSERT INTO tags(topic,memory,stamp) VALUES(?,?,?)"
            if self._interned
            else "INSERT INTO tags(concept,memory,stamp) VALUES(?,?,?)",
            [(t, key, stamp) for t in tags],
        )
        return key

    def put_clip(self, records, *, agent, picture_codec="hevc"):
        """Commit (time_ms, value, concepts, image) entries as one HEVC or exact RGB clip."""
        clip = self._prepare_clip(records, agent, picture_codec)
        return self._commit_clip(agent, *clip)

    def put_clips(self, clips, *, agent, picture_codec="hevc"):
        """Write ordered clips with one clip of lookahead. Return the record count.

        Each clip commits independently. On failure, earlier commits remain
        visible and the producer may have yielded one additional clip.
        """
        count = 0
        pending = None
        with ThreadPoolExecutor(max_workers=1) as writer:
            try:
                for records in clips:
                    clip = self._prepare_clip(records, agent, picture_codec)
                    if pending is not None:
                        previous, pending = pending, None
                        count += len(previous.result())
                    pending = writer.submit(self._commit_clip, agent, *clip)
                    del clip
            finally:
                # Surface a failed commit even if the producer also failed.
                if pending is not None:
                    count += len(pending.result())
        return count

    def _prepare_clip(self, records, agent, picture_codec):
        if picture_codec not in ("hevc", "rgb", "xor"):
            raise ValueError("Expected hevc, rgb or xor for picture_codec")
        lossless = picture_codec != "hevc"
        if not (self.codec == "hybrid" or (lossless and self.codec == "zstd")):
            raise ValueError("Use hybrid mode or request a lossless clip in zstd mode")
        prepared = []
        for stamp, value, concepts, image in records:
            if len(prepared) >= self.batch or image is None:
                raise ValueError("Expected at most one batch of images")
            tags = self._validate_author(agent, concepts)
            if not isinstance(image, Image.Image) or image.size != VIEW:
                raise ValueError("Expected a 960x576 image")
            if (lossless or self.exact_box) and image.mode != "RGB":
                raise ValueError("Lossless pixels require RGB input")
            stamp, raw, _ = self._prepare(value, stamp, None)
            prepared.append((stamp, raw, tags, image.convert("RGB")))
        n = len(prepared)
        if not n:
            raise ValueError("Expected a nonempty clip")
        if lossless:
            images = [row[3] for row in prepared]
            regions = bytearray()
            if self.exact_box:
                for image in images:
                    _mask_region(image, self.exact_box, regions)
            prefix = _region_prefix(regions, self.exact_box)
            frames = None
            prefix += _encode_rgb(images, picture_codec == "xor")
        else:
            frames, prefix = _pack_views(
                (row[3] for row in prepared), n, self.exact_box
            )
        data = zstd.ZstdCompressor(level=3).compress(
            b"\n".join(row[1] for row in prepared)
        )
        if _unpack_zstd(data, n) != [row[1] for row in prepared]:
            raise RuntimeError("Invalid clip records")
        return [row[:3] for row in prepared], data, frames, prefix

    def _commit_clip(self, agent, prepared, data, frames, payload):
        n = len(prepared)
        if frames is not None:
            # Hardware work must not hold the database lock. A concurrent
            # staged write can commit first, so drain it before assigning IDs.
            with self._video_lock:
                self._check()
                if self._video is None:
                    raise RuntimeError("Video encoder unavailable")
                payload += self._video.encode(frames)
        with self.cv:
            self._check()
            while self.pending:
                self.flush()
            keys = []
            with self.db:
                for stamp, raw, tags in prepared:
                    if self._interned:
                        tags = list(self._tag_ids(tags))
                    keys.append(
                        self._insert(
                            agent, tags, stamp, raw, hashlib.sha256(raw).digest()
                        )
                    )
                end = keys[-1]
                updates = [(end, i, b"", key) for i, key in enumerate(keys)]
                self._store(end, data, n, "zstd", updates, (keys, payload))
            self.last = self.done = end
            self.video_batches += int(frames is not None)
            self.batches += 1
            self.cv.notify_all()
            return keys

    def _append(self, prepared, agent, tags, groups=None):
        keys = []
        with self.cv:
            self.cv.wait_for(
                lambda: (
                    self.pending + len(prepared) <= 2 * self.batch
                    or self.closed
                    or self.error
                )
            )
            self._check()
            with self.db:
                if groups is None:
                    if self._interned:
                        tags = list(self._tag_ids(tags))
                    groups = [tags] * len(prepared)
                elif self._interned:
                    lookup = {
                        tag: next(self._tag_ids([tag])) for tag in set().union(*groups)
                    }
                    groups = [[lookup[t] for t in group] for group in groups]
                for (stamp, raw, image), group in zip(prepared, groups, strict=True):
                    key = self._insert(
                        agent, group, stamp, raw, hashlib.sha256(raw).digest()
                    )
                    self.db.execute(
                        "INSERT INTO staging VALUES(?,?,?)",
                        (
                            key,
                            raw,
                            image.convert("RGB").tobytes()
                            if image is not None
                            else None,
                        ),
                    )
                    keys.append(key)
            if not self.pending:
                self.deadline = time.monotonic() + self.delay
            self.pending += len(keys)
            self.last = keys[-1]
            self.cv.notify_all()
            return keys

    def _run(self):
        try:
            if self.codec in _PACKED:
                encoder = LiveEncoder(PAGE, PAGE, quality=100)
            elif self.codec == "hevc":
                encoder = LiveEncoder(W, H)
            else:
                encoder = zstd.ZstdCompressor(level=3)
            video = LiveEncoder(*VIEW, quality=65) if self.codec == "hybrid" else None
            self._video = video
            self.ready.set()
            try:
                while True:
                    with self.cv:
                        self.cv.wait_for(lambda: self.pending or self.closed)
                        if not self.pending:
                            return
                        if (
                            not self.closed
                            and self.done >= self.target
                            and self.pending < self.batch
                            and self.deadline > time.monotonic()
                        ):
                            self.cv.wait(max(0, self.deadline - time.monotonic()))
                            continue
                        rows = self.db.execute(
                            "SELECT s.id,s.value AS raw,m.digest FROM staging s JOIN memories m ON m.id=s.id ORDER BY s.id LIMIT ?",
                            (self.batch,),
                        ).fetchall()
                        pictures = self.db.execute(
                            "SELECT id,rgb FROM staging WHERE id<=? AND rgb IS NOT NULL ORDER BY id",
                            (rows[-1]["id"],),
                        ).fetchall()
                    clip = None
                    if pictures:
                        with self._video_lock:
                            clip = _encode_clip(video, pictures, self.exact_box)
                    del pictures
                    self._seal(encoder, rows, clip)
                    del rows
            finally:
                if video is not None:
                    with self._video_lock:
                        self._video = None
                        video.close()
                if self.codec in _VIDEO:
                    encoder.close()
        except Exception as exc:  # noqa: BLE001 - propagate worker exceptions to waiting callers
            with self.cv:
                self.error = exc
                self.ready.set()
                self.cv.notify_all()

    def _seal(self, encoder, rows, clip):
        n = len(rows)
        count = n
        codec = self.codec if self.codec in _VIDEO else "zstd"
        if self.codec in _PACKED:
            data, count, updates, codec = _pack_segment(encoder, rows, codec)
        elif self.codec != "hevc":
            # Compact JSON cannot contain literal newlines inside a record.
            data = encoder.compress(b"\n".join(row["raw"] for row in rows))
            decoded = _unpack_zstd(data, n)
            updates = []
            for i, (key, _, digest) in enumerate(rows):
                _verify(decoded[i], digest)
                updates.append((rows[-1][0], i, b"", key))
        else:
            frames = np.full((n, H * 3 // 2, W), 512, np.uint16)
            frames[:, :H] = 128
            for frame, (_, raw, _) in zip(frames, rows):
                bits = np.unpackbits(np.frombuffer(raw, np.uint8))
                frame[:H].flat[: len(bits)] = 128 + np.uint16(768) * bits.astype(
                    np.uint16
                )
            data = encoder.encode(frames)
            decoded = _decode(data, n)
            updates = []
            for i, (key, raw, digest) in enumerate(rows):
                fix = _repair(raw, decoded[i])
                _restore(decoded[i], len(raw), fix, digest)
                updates.append((rows[-1][0], i, fix, key))
        with self.cv:
            with self.db:
                self._store(rows[-1][0], data, count, codec, updates, clip)
            self.done = rows[-1][0]
            self.pending -= n
            self.video_batches += int(clip is not None or self.codec in _VIDEO)
            self.batches = encoder.batches if self.codec in _VIDEO else self.batches + 1
            self.cv.notify_all()

    def _store(self, end, data, count, codec, updates, clip):
        self.db.execute(
            "INSERT INTO segments(id,data,count,codec) VALUES(?,?,?,?)",
            (
                end,
                data,
                count,
                codec,
            ),
        )
        self.db.executemany(
            "UPDATE memories SET raw=NULL,segment=?,frame=?,fix=? WHERE id=?",
            updates,
        )
        if clip is not None:
            ids, payload = clip
            self.db.execute(
                "INSERT INTO clips VALUES(?,?,?,?)",
                (end, payload, len(ids), hashlib.sha256(payload).digest()),
            )
            self.db.executemany(
                "INSERT INTO pictures VALUES(?,?,?)",
                [(key, end, i) for i, key in enumerate(ids)],
            )
        self.db.execute("DELETE FROM staging WHERE id<=?", (end,))
        if self.keep:
            old = self.db.execute(
                "SELECT id FROM segments ORDER BY id DESC LIMIT 1 OFFSET ?",
                (self.keep,),
            ).fetchone()
            if old:
                self.db.execute("DELETE FROM clips WHERE id<=?", tuple(old))
                self.db.execute("DELETE FROM pictures WHERE id<=?", tuple(old))
                self.db.execute("DELETE FROM tags WHERE memory<=?", tuple(old))
                self.db.execute("DELETE FROM memories WHERE id<=?", tuple(old))
                self.db.execute("DELETE FROM segments WHERE id<=?", tuple(old))

    def find(
        self, concept=None, *, since_ms=0, until_ms=2**63 - 1, after_id=None, limit=20
    ):
        """Newest event first, or forward in arrival order with after_id."""
        if not 1 <= _number(limit) <= 100:
            raise ValueError("Limit must be 1..100")
        sql = "SELECT id,time_ms,agent FROM memories WHERE time_ms BETWEEN ? AND ?"
        args = [_number(since_ms), _number(until_ms)]
        if concept is not None:
            sql = "SELECT m.id,m.time_ms,m.agent FROM tag_lookup t JOIN memories m ON m.id=t.memory WHERE t.stamp BETWEEN ? AND ? AND t.concept=?"
            args.append(_tag(concept))
        if after_id is None:
            sql += (
                " ORDER BY t.stamp DESC,t.memory DESC"
                if concept is not None
                else " ORDER BY time_ms DESC,id DESC"
            )
        else:
            sql += (
                " AND t.memory>? ORDER BY t.memory"
                if concept is not None
                else " AND id>? ORDER BY id"
            )
            args.append(_number(after_id))
        with self.cv:
            self._check()
            rows = self.db.execute(sql + " LIMIT ?", [*args, limit]).fetchall()
            groups = self._page_tags(rows)
            return [dict(r, concepts=groups[r["id"]]) for r in rows]

    def _page_tags(self, rows):
        # One bounded query for all records on the page, including sparse matches.
        groups = {row["id"]: [] for row in rows}
        if groups:
            marks = ",".join("?" for _ in groups)
            for key, concept in self.db.execute(
                f"SELECT memory,concept FROM tag_lookup WHERE memory IN ({marks}) ORDER BY concept",
                tuple(groups),
            ):
                groups[key].append(concept)
        return groups

    def concepts(self):
        with self.cv:
            self._check()
            return [
                r[0]
                for r in self.db.execute(
                    "SELECT concept FROM tag_names ORDER BY concept LIMIT 50"
                    if self._interned
                    else "SELECT DISTINCT concept FROM tags ORDER BY concept LIMIT 50"
                )
            ]

    @staticmethod
    def _fields(fields):
        if fields is not None and (
            not isinstance(fields, list)
            or not 1 <= len(fields) <= 32
            or not all(isinstance(f, str) for f in fields)
        ):
            raise ValueError("Expected 1..32 field names")
        return None if fields is None else fields.copy()

    _SELECT = """SELECT m.*,p.value AS pending,
        (p.rgb IS NOT NULL OR EXISTS(SELECT 1 FROM pictures WHERE id=m.id)) AS has_picture
        FROM memories m LEFT JOIN staging p ON p.id=m.id WHERE """

    def _capture(self, rows, *, include_tags=True):
        """Copy segment payloads once under the writer lock, then decode outside."""
        segments = {}
        records = []
        groups = self._page_tags(rows) if include_tags else None
        for row in rows:
            seg = row["segment"]
            if seg is not None and seg not in segments:
                segments[seg] = self.db.execute(
                    "SELECT data,count,codec FROM segments WHERE id=?", (seg,)
                ).fetchone()
            records.append((row, groups[row["id"]] if groups is not None else []))
        return records, segments

    @staticmethod
    def _read_page(captured, fields):
        records, segments = captured
        result = []
        active = None
        for row, tags in records:
            raw = row["pending"]
            if raw is None:
                seg = row["segment"]
                if seg is None or segments[seg] is None:
                    raise RuntimeError("Missing segment")
                if active != seg:
                    data, n, codec = segments[seg]
                    if codec == "zstd":
                        values = _unpack_zstd(data, n)
                    elif codec == "hevc":
                        values = _decode(data, n)
                    elif codec == "splice":
                        values = _decode_splice(data, n)
                    elif codec == "packed":
                        values = _decode_packed(data, n)
                    else:
                        raise RuntimeError("Unknown segment codec")
                    active = seg
                pos = row["frame"]
                if codec in _PACKED:
                    if (
                        pos < 0
                        or not 0 < row["size"] <= CAPACITY
                        or pos + row["size"] > len(values)
                    ):
                        raise RuntimeError("Invalid packed memory offset")
                    frame = values[pos : pos + row["size"]]
                else:
                    frame = values[pos]
                if codec in _VIDEO:
                    raw = _restore(frame, row["size"], row["fix"], row["digest"])
                else:
                    raw = frame
                    _verify(raw, row["digest"])
            else:
                _verify(raw, row["digest"])
            value = json.loads(raw)
            if fields is not None:
                if not isinstance(value, dict) or any(f not in value for f in fields):
                    raise ValueError("Missing projection field")
                value = {f: value[f] for f in fields}
            result.append(
                {
                    "id": row["id"],
                    "agent": row["agent"],
                    "time_ms": row["time_ms"],
                    "concepts": tags,
                    "value": value,
                    "has_picture": bool(row["has_picture"]),
                }
            )
        return result

    def _check_event_labels(self, source, concept, author, label):
        # Validate only newly appended IDs, including backdated events. Pruned
        # histories are rejected by the caller. Reopened timelines start cold.
        key = (concept, author, label)
        through = self._labels_through.get(key, 0)
        if through == self.last:
            return
        if label is None:
            test = "s.concept IN (?,?)"
            args = (concept + ":ok", concept + ":fail")
        else:
            test = "substr(s.concept,1,?)=?"
            args = (len(label), label)
        invalid = self.db.execute(
            "SELECT 1 "
            + source
            + """
            AND t.memory>? AND (SELECT count(*) FROM tag_lookup s
              WHERE s.memory=t.memory AND """
            + test
            + ") != 1 LIMIT 1",
            (concept, author, through, *args),
        ).fetchone()
        if invalid:
            raise ValueError(
                "Incomplete outcome history"
                if label is None
                else "Incomplete action argument history"
            )
        if len(self._labels_through) >= 128:
            self._labels_through.pop(next(iter(self._labels_through)))
        self._labels_through[key] = self.last

    def recall_event(
        self, *, concept, author, occurrence=None, success=None, argument=None
    ):
        """Count only this author's events. Never infer a rank across missing labels."""
        if (
            not isinstance(author, str)
            or not author
            or (success is not None and type(success) is not bool)
        ):
            raise ValueError("Expected author and optional boolean outcome")
        concept = _tag(concept)
        offset = 0 if occurrence is None else _number(occurrence) - 1
        if offset < 0:
            raise ValueError("Occurrences start at one")
        order = "DESC" if occurrence is None else "ASC"
        with self.cv:
            self._check()
            oldest = self.db.execute("SELECT min(id) FROM memories").fetchone()[0]
            if oldest is not None and oldest > 1:
                raise ValueError("Event history was pruned")
            source = """FROM tag_lookup t JOIN memories m ON m.id=t.memory
                   WHERE t.concept=? AND m.agent=?"""
            tags = [concept]
            if success is not None:
                self._check_event_labels(source, concept, author, None)
                tags.insert(0, concept + (":ok" if success else ":fail"))
            if argument is not None:
                from .event_feed import argument_tag

                prefix, tag = argument_tag(argument)
                self._check_event_labels(source, concept, author, prefix)
                tags.insert(0, tag)
            # Start in chronological order on the most specific tag, then
            # intersect the remaining labels before applying the ordinal.
            source += (
                " AND EXISTS (SELECT 1 FROM tag_lookup s WHERE s.memory=t.memory AND s.concept=?)"
                * (len(tags) - 1)
            )
            params = [tags[0], author, *tags[1:]]
            match = self.db.execute(
                "SELECT t.memory "
                + source
                + f" ORDER BY t.stamp {order},t.memory {order} LIMIT 1 OFFSET ?",
                (*params, offset),
            ).fetchone()
            if match is None:
                raise KeyError(concept)
            row = self.db.execute(self._SELECT + "m.id=?", (match[0],)).fetchone()
            captured = self._capture([row])
        return self._read_page(captured, None)[0]

    def recall(
        self, id=None, *, concept=None, until_ms=None, fields=None, occurrence=None
    ):
        """Select by ID or concept. Occurrences count retained matches from one in time order."""
        fields = self._fields(fields)
        with self.cv:
            self._check()
            if id is None and concept is not None:
                cutoff = 2**63 - 1 if until_ms is None else _number(until_ms)
                if occurrence is None:
                    order, offset = "stamp DESC,memory DESC", 0
                else:
                    if not _number(occurrence):
                        raise ValueError("Occurrences start at one")
                    order, offset = "stamp,memory", occurrence - 1
                match = self.db.execute(
                    "SELECT memory FROM tag_lookup WHERE concept=? AND stamp<=? "
                    f"ORDER BY {order} LIMIT 1 OFFSET ?",
                    (_tag(concept), cutoff, offset),
                ).fetchone()
                if match is None:
                    raise KeyError(concept)
                id = match[0]
            elif (
                id is None
                or concept is not None
                or until_ms is not None
                or occurrence is not None
            ):
                raise ValueError(
                    "Supply an ID or a concept with optional cutoff and occurrence"
                )
            row = self.db.execute(self._SELECT + "m.id=?", (_number(id),)).fetchone()
            if row is None:
                raise KeyError(id)
            captured = self._capture([row])
        return self._read_page(captured, fields)[0]

    def catch_up(self, *, cursor=None, concept=None, fields=None, limit=20):
        """Read a bounded arrival-order page. Resume with the returned cursor alone."""
        if not 1 <= _number(limit) <= 64:
            raise ValueError("Limit must be 1..64")
        after = 0
        through = None
        if cursor is not None:
            if (
                not isinstance(cursor, dict)
                or set(cursor) != {"stream", "after", "through", "concept", "fields"}
                or concept is not None
                or fields is not None
            ):
                raise ValueError("Expected an unchanged cursor without new filters")
            after = _number(cursor["after"])
            if cursor["through"] is not None:
                through = _number(cursor["through"])
                if through <= after:
                    raise ValueError("Invalid cursor range")
            concept = cursor["concept"]
            fields = cursor["fields"]
        concept = _tag(concept) if concept is not None else None
        fields = self._fields(fields)
        with self.cv:
            self._check()
            oldest = self.db.execute("SELECT min(id) FROM memories").fetchone()[0]
            if cursor is not None:
                if (
                    cursor["stream"] != self.stream_id
                    or max(after, through or 0) > self.last
                ):
                    return {
                        "status": "reset",
                        "records": [],
                        "cursor": None,
                        "oldest": oldest,
                    }
                if oldest is not None and oldest > after + 1:
                    return {
                        "status": "expired",
                        "records": [],
                        "cursor": None,
                        "oldest": oldest,
                    }
            if through is None:
                through = self.last
            if concept is None:
                sql = "m.id>? AND m.id<=? ORDER BY m.id LIMIT ?"
                params = (after, through, limit + 1)
            else:
                sql = """m.id IN (SELECT memory FROM tag_lookup WHERE concept=? AND memory>? AND memory<=?
                    ORDER BY memory LIMIT ?) ORDER BY m.id"""
                params = (concept, after, through, limit + 1)
            rows = self.db.execute(self._SELECT + sql, params).fetchall()
            more = len(rows) > limit
            captured = self._capture(rows[:limit])
        records = self._read_page(captured, fields)
        next_cursor = {
            "stream": self.stream_id,
            "after": records[-1]["id"] if more else through,
            "through": through if more else None,
            "concept": concept,
            "fields": fields,
        }
        return {
            "status": "ok",
            "records": records,
            "cursor": next_cursor,
            "more": more,
            "oldest": oldest,
            "truncated": cursor is None and oldest is not None and oldest > 1,
        }

    def picture(self, id, *, require_lossless=False, box=None):
        """Read a frame or a Pillow box, bypassing HEVC for exact subregions."""
        box = _box(box) if box is not None else _FULL

        def crop(image):
            return image if box == _FULL else image.crop(box)

        if type(require_lossless) is not bool:
            raise ValueError("Expected a boolean lossless requirement")
        with self.cv:
            self._check()
            row = self.db.execute(
                "SELECT rgb FROM staging WHERE id=?", (_number(id),)
            ).fetchone()
            if row and row[0] is not None:
                return crop(Image.frombytes("RGB", VIEW, row[0]))
            row = self.db.execute(
                "SELECT c.data,c.digest,c.count,p.position FROM pictures p JOIN clips c ON p.clip=c.id WHERE p.id=?",
                (id,),
            ).fetchone()
            if not row:
                raise KeyError(id)
        return self._decode_picture(row, box, require_lossless)

    @staticmethod
    def _decode_picture(row, box, require_lossless):
        data, digest, n, pos = row
        _verify(data, digest)
        if not 0 <= pos < n <= 64:
            raise RuntimeError("Invalid picture position")
        patch = None
        if data.startswith(_REGION_MAGIC):
            bounds, patch, data = _region(data, n, pos)
            x, y, r, b = bounds
            if x <= box[0] and y <= box[1] and box[2] <= r and box[3] <= b:
                if box == bounds:
                    return patch
                return patch.crop((box[0] - x, box[1] - y, box[2] - x, box[3] - y))
        if data.startswith(_RGB_HEADERS):
            frames = _decode_rgb(data, n)
            rgb = (
                np.bitwise_xor.reduce(frames[: pos + 1], axis=0)
                if data.startswith(_RGB_XOR)
                else frames[pos]
            )
            result = Image.frombytes("RGB", VIEW, rgb.tobytes())
        else:
            if require_lossless:
                raise LossyPictureError("Requested pixels include lossy HEVC")
            frame = vt_decode_color_at(
                data, width=VIEW[0], height=VIEW[1], expected_frames=n, position=pos
            )
            result = _rgb_box(frame, box)
            if patch is not None:
                result.paste(patch, (bounds[0] - box[0], bounds[1] - box[1]))
            return result
        if patch is not None:
            result.paste(patch, bounds)
        return result if box == _FULL else result.crop(box)

    def flush(self):
        with self.cv:
            self._check()
            target = self.target = self.last
            self.cv.notify_all()
            self.cv.wait_for(lambda: self.done >= target or self.error or self.closed)
            self._check()

    def close(self):
        with self.cv:
            self.closed = True
            self.cv.notify_all()
        self.worker.join()
        self.db.close()
        if self.error:
            raise RuntimeError("Stream writer failed") from self.error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
