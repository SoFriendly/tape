"""A sparse reference map built strictly from cells in committed observations."""

from collections import OrderedDict
from hashlib import sha256
from struct import pack

import numpy as np
import zstandard as zstd

from .grid import _recover, _unpack, _verified
from .vt_native import LiveEncoder

DISCOVERY_CODECS = (
    "discoveries-motion",
    "discoveries-zstd",
    "discoveries-hybrid",
    "discoveries-compact",
)
CODECS = ("observed-motion", "observed-zstd", *DISCOVERY_CODECS)
SIDE = 256
CACHE = 128


def create(db, codec=None):
    if codec in DISCOVERY_CODECS:
        from .discoveries import create as create_discoveries

        return create_discoveries(db)

    db.execute("""CREATE TABLE observed_tiles(
        x INTEGER,y INTEGER,mask BLOB,video BLOB,side BLOB,checksum BLOB,
        PRIMARY KEY(x,y)) WITHOUT ROWID""")


def _checksum(key, mask, digest):
    return sha256(pack("<qq", *key) + mask + digest).digest()


def open_map(db, codec):
    if codec in DISCOVERY_CODECS:
        from .discoveries import DiscoveryMap

        return DiscoveryMap(db, codec)
    return ObservedMap(db, codec)


class ObservedMap:
    """Only unknown cells can change. Later coverage never changes an earlier prediction."""

    def __init__(self, db, codec):
        self.db = db
        self.mode = codec.removeprefix("observed-")
        self.tiles = OrderedDict()
        self.dirty = set()
        self.encoder = None
        self.version = None

    def close(self):
        if self.encoder is not None:
            self.encoder.close()
            self.encoder = None
        self.discard()

    def discard(self):
        self.tiles.clear()
        self.dirty.clear()

    def refresh(self):
        version = self.db.execute("PRAGMA data_version").fetchone()[0]
        if version != self.version:
            self.discard()
            self.version = version

    def _load(self, key, learning):
        row = self.db.execute(
            "SELECT mask,video,side,checksum FROM observed_tiles WHERE x=? AND y=?", key
        ).fetchone()
        if row is None:
            if not learning:
                raise OSError("Missing observed tile")
            return np.zeros((SIDE, SIDE), np.uint8), np.zeros((SIDE, SIDE), bool)
        packed, video, side, checksum = row
        tile = _unpack(video, side, (1, SIDE, SIDE), self.mode)[0]
        if _checksum(key, packed, sha256(tile).digest()) != checksum:
            raise OSError("Corrupt observed tile")
        bits = zstd.ZstdDecompressor().decompress(
            packed, max_output_size=SIDE * SIDE // 8
        )
        mask = (
            np.unpackbits(np.frombuffer(bits, np.uint8)).reshape(SIDE, SIDE).view(bool)
        )
        return tile.copy(), mask

    def _save(self, key):
        if key not in self.dirty:
            return
        if not self.db.in_transaction:
            raise RuntimeError("Map update outside journal transaction")
        tile, _ = self.tiles[key]
        if self.mode == "motion" and self.encoder is None:
            self.encoder = LiveEncoder(SIDE, SIDE, quality=100)
        ((video, side, digest),) = _verified(
            [0], tile[None], None, 1, self.mode, 100, 3, self.encoder
        )
        self._store(key, video, side, digest)

    def _store(self, key, video, side, digest):
        packed = zstd.ZstdCompressor(level=3).compress(np.packbits(self.tiles[key][1]))
        self.db.execute(
            "INSERT OR REPLACE INTO observed_tiles VALUES(?,?,?,?,?,?)",
            (*key, packed, video, side, _checksum(key, packed, digest)),
        )
        self.dirty.remove(key)

    def _save_tiles(self, keys):
        if not self.db.in_transaction:
            raise RuntimeError("Map update outside journal transaction")
        if self.encoder is None:
            self.encoder = LiveEncoder(SIDE, SIDE, quality=100)
        source = np.stack([self.tiles[k][0] for k in keys])
        videos = self.encoder.encode_tiles(source)
        decoded = _recover(b"".join(videos), source.shape, self.mode)
        for key, tile, video, restored in zip(
            keys, source, videos, decoded, strict=True
        ):
            side = b""
            if not np.array_equal(tile, restored):
                side = zstd.ZstdCompressor(level=3).compress(tile ^ restored)
                if not np.array_equal(
                    _unpack(video, side, (1, SIDE, SIDE), self.mode)[0], tile
                ):
                    raise ValueError("Map tile correction failed")
            self._store(key, video, side, sha256(tile).digest())

    def flush(self):
        keys = sorted(self.dirty)
        for start in range(0, len(keys), 32):
            group = keys[start : start + 32]
            if self.mode == "motion" and len(group) > 1:
                self._save_tiles(group)
            else:
                for key in group:
                    self._save(key)

    def _tile(self, key, learning):
        if key in self.tiles:
            self.tiles.move_to_end(key)
        else:
            if len(self.tiles) >= CACHE:
                self._save(next(iter(self.tiles)))
                self.tiles.popitem(last=False)
            self.tiles[key] = self._load(key, learning)
        return self.tiles[key]

    def _learn(self, key, region, mask):
        """Hook for storage modes tracking just the newly covered cells."""

    def project(self, shape, positions, source=None):
        """Scan in turn, row, column order. Capture only the first value for each coordinate."""
        n, rows, cols, _ = positions.shape
        height, width = shape
        h, w = height // rows, width // cols
        learning = source is not None
        # Frequent revisits to a single tile can take one vectorized slice.
        if n > 1 and h <= SIDE and w <= SIDE:
            xs, ys = positions[..., 0], positions[..., 1]
            x0, y0 = int(xs.min()), int(ys.min())
            x1, y1 = int(xs.max()) + w, int(ys.max()) + h
            tx, ty = x0 // SIDE, y0 // SIDE
            if x1 <= (tx + 1) * SIDE and y1 <= (ty + 1) * SIDE:
                tile, mask = self._tile((tx, ty), learning)
                dx, dy = tx * SIDE, ty * SIDE
                if mask[y0 - dy : y1 - dy, x0 - dx : x1 - dx].all():
                    windows = np.lib.stride_tricks.sliding_window_view(tile, (h, w))
                    crops = windows[ys - dy, xs - dx]
                    return crops.transpose(0, 1, 3, 2, 4).reshape(n, height, width)
        result = np.empty((n, height, width), np.uint8)
        for t, r, c in np.ndindex(n, rows, cols):
            x, y = map(int, positions[t, r, c])
            for ty in range(y // SIDE, (y + h - 1) // SIDE + 1):
                for tx in range(x // SIDE, (x + w - 1) // SIDE + 1):
                    key = tx, ty
                    tile, mask = self._tile(key, learning)
                    left, top = tx * SIDE, ty * SIDE
                    x0, x1 = max(x, left), min(x + w, left + SIDE)
                    y0, y1 = max(y, top), min(y + h, top + SIDE)
                    region = (slice(y0 - top, y1 - top), slice(x0 - left, x1 - left))
                    view = (
                        t,
                        slice(r * h + y0 - y, r * h + y1 - y),
                        slice(c * w + x0 - x, c * w + x1 - x),
                    )
                    if not learning and not mask[region].all():
                        raise OSError("Missing observation coverage")
                    if learning and not mask[region].all():
                        self._learn(key, region, mask)
                        np.copyto(tile[region], source[view], where=~mask[region])
                        mask[region] = True
                        self.dirty.add(key)
                    result[view] = tile[region]
        return result
