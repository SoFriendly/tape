"""Append each newly observed cell once, grouped across simultaneous cameras."""

from collections import OrderedDict
from hashlib import sha256
from struct import Struct

import numpy as np
import zstandard as zstd

from .grid import _unpack, _verified
from .observed_map import SIDE, ObservedMap
from .vt_native import LiveEncoder

HEIGHT, WIDTH = 64, 128
AREA = HEIGHT * WIDTH
GROUP = 16
MASK = SIDE * SIDE // 8
ENTRY = Struct("<ii")
PAGE_CACHE = 32
MAX_TILE_PAGES = 16


def create(db):
    db.execute("""CREATE TABLE discoveries(
        id INTEGER PRIMARY KEY, n INTEGER, masks BLOB, video BLOB, side BLOB, digest BLOB)""")
    db.execute("""CREATE TABLE observed_tiles(
        x INTEGER,y INTEGER,page INTEGER,PRIMARY KEY(x,y,page)) WITHOUT ROWID""")


class DiscoveryMap(ObservedMap):
    """Each reference tile is reconstructed from disjoint first-sighting masks."""

    def __init__(self, db, codec):
        super().__init__(db, codec)
        self.compact = codec in ("discoveries-hybrid", "discoveries-compact")
        self.mode = (
            "motion"
            if codec in ("discoveries-motion", "discoveries-hybrid")
            else "zstd"
        )
        self.changes = {}
        self.pages = OrderedDict()

    def discard(self):
        super().discard()
        self.changes.clear()
        self.pages.clear()

    def _learn(self, key, region, mask):
        if key not in self.changes:
            self.changes[key] = np.zeros((SIDE, SIDE), bool)
        self.changes[key][region] |= ~mask[region]

    def _save(self, key):
        if key in self.dirty:
            self._groups([key])

    def flush(self):
        self._groups(sorted(self.dirty))

    def _groups(self, keys):
        if keys and not self.db.in_transaction:
            raise RuntimeError("Discovery outside transaction")
        group = []
        replace = []
        total = 0
        for key in keys:
            # Older files can already have more than the current limit.
            merge = self.db.execute(
                "SELECT 1 FROM observed_tiles WHERE x=? AND y=? LIMIT 1 OFFSET ?",
                (*key, MAX_TILE_PAGES - 1),
            ).fetchone()
            if merge:
                # First observations are immutable even when live labels change.
                self.changes[key] = self.tiles[key][1]
            count = int(np.count_nonzero(self.changes[key]))
            if len(group) == GROUP or total + count > 64 * AREA:
                self._write(group, replace)
                group = []
                replace = []
                total = 0
            if merge:
                replace.append(key)
            group.append(key)
            total += count
        if group:
            self._write(group, replace)

    def _write(self, keys, replace):
        parts = []
        meta = bytearray()
        for key in keys:
            change = self.changes[key]
            meta.extend(ENTRY.pack(*key))
            meta.extend(np.packbits(change).tobytes())
            parts.append(self.tiles[key][0][change])
        total = sum(map(len, parts))
        if self.compact and total < AREA:
            # Negative counts store the exact byte length of a CPU fragment.
            n = -total
            source = np.concatenate(parts).reshape(1, 1, total)
            mode, encoder = "zstd", None
        else:
            n = (total + AREA - 1) // AREA
            source = np.zeros((n, HEIGHT, WIDTH), np.uint8)
            source.ravel()[:total] = np.concatenate(parts)
            if self.mode == "motion" and self.encoder is None:
                self.encoder = LiveEncoder(WIDTH, HEIGHT, quality=100)
            mode, encoder = self.mode, self.encoder
        ((video, side, digest),) = _verified(
            [0], source, None, len(source), mode, 100, 3, encoder
        )
        masks = zstd.ZstdCompressor(level=3).compress(meta)
        checksum = sha256(masks + digest).digest()
        page = self.db.execute(
            "INSERT INTO discoveries(n,masks,video,side,digest) VALUES(?,?,?,?,?)",
            (n, masks, video, side, checksum),
        ).lastrowid
        self.db.executemany(
            "INSERT INTO observed_tiles VALUES(?,?,?)", ((*key, page) for key in keys)
        )
        if replace:
            self._retire(replace, page)
        for key in keys:
            self.dirty.remove(key)
            del self.changes[key]

    def _retire(self, keys, new_page):
        # A page can still be needed by cameras that stopped exploring.
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS discovery_refs ON observed_tiles(page)"
        )
        retired = set()
        for key in keys:
            retired.update(
                row[0]
                for row in self.db.execute(
                    "DELETE FROM observed_tiles WHERE x=? AND y=? AND page<? RETURNING page",
                    (*key, new_page),
                )
            )
        self.db.executemany(
            """DELETE FROM discoveries WHERE id=? AND NOT EXISTS
               (SELECT 1 FROM observed_tiles WHERE page=discoveries.id)""",
            ((page,) for page in retired),
        )
        for page in retired:
            self.pages.pop(page, None)

    def _page(self, page):
        if page in self.pages:
            self.pages.move_to_end(page)
            return self.pages[page]
        row = self.db.execute(
            "SELECT n,masks,video,side,digest FROM discoveries WHERE id=?", (page,)
        ).fetchone()
        if not row or type(row[0]) is not int:
            raise OSError("Invalid discovery page")
        n, masks, video, side, checksum = row
        if self.compact and -AREA < n < 0 and video == b"":
            try:
                if zstd.frame_content_size(side) != -n:
                    raise OSError("Invalid fragment size")
                data = zstd.ZstdDecompressor().decompress(side, allow_extra_data=False)
            except (zstd.ZstdError, TypeError) as exc:
                raise OSError("Invalid discovery fragment") from exc
            raw = np.frombuffer(data, np.uint8)
        elif 1 <= n <= 64:
            raw = _unpack(video, side, (n, HEIGHT, WIDTH), self.mode).reshape(-1)
        else:
            raise OSError("Invalid discovery page")
        if sha256(masks + sha256(raw).digest()).digest() != checksum:
            raise OSError("Corrupt discovery page")
        stride = ENTRY.size + MASK
        meta = zstd.ZstdDecompressor().decompress(masks, max_output_size=GROUP * stride)
        if not 0 < len(meta) <= GROUP * stride or len(meta) % stride:
            raise OSError("Invalid discovery masks")
        offset = 0
        entries = {}
        for i in range(0, len(meta), stride):
            key = ENTRY.unpack_from(meta, i)
            bits = np.frombuffer(meta, np.uint8, MASK, i + ENTRY.size)
            mask = np.unpackbits(bits).reshape(SIDE, SIDE).view(bool)
            end = offset + int(np.count_nonzero(mask))
            if key in entries or not offset < end <= len(raw):
                raise OSError("Invalid discovery range")
            entries[key] = bits, raw[offset:end]
            offset = end
        if n < 0 and offset != -n:
            raise OSError("Unused discovery labels")
        if len(self.pages) >= PAGE_CACHE:
            self.pages.popitem(last=False)
        self.pages[page] = entries
        return entries

    def _load(self, key, learning):
        # Pin the links and their payloads together if a live writer compacts
        # between the last index row and the corresponding payload read.
        if self.db.in_transaction:
            return self._read_tile(key, learning)
        self.db.execute("BEGIN")
        try:
            return self._read_tile(key, learning)
        finally:
            self.db.rollback()

    def _read_tile(self, key, learning):
        tile = np.zeros((SIDE, SIDE), np.uint8)
        mask = np.zeros_like(tile, bool)
        for (page,) in self.db.execute(
            "SELECT page FROM observed_tiles WHERE x=? AND y=? ORDER BY page", key
        ):
            entry = self._page(page).get(key)
            if entry is None:
                raise OSError("Invalid discovery index")
            bits, values = entry
            selected = np.unpackbits(bits).reshape(SIDE, SIDE).view(bool)
            if np.any(mask & selected):
                raise OSError("Overlapping discovery masks")
            tile[selected] = values
            mask |= selected
        if not learning and not mask.any():
            raise OSError("Missing discovery tile")
        return tile, mask
