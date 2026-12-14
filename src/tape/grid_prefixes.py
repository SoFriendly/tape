"""Bounded, transaction-local sharing of exact bytes between live grid blocks."""

from hashlib import sha256

from .grid import _MASK_LENGTH, _SPARSE

CODECS = (*_SPARSE, "motion-steps", "steps")
_LIMIT = 16
_MAX_BYTES = 512
_START = b"\0\0\0\1"
_TAG = b"\xff"


def create(db):
    db.execute(
        "CREATE TABLE grid_prefixes(id INTEGER PRIMARY KEY, data BLOB, digest BLOB)"
    )


def _intern(db, prefix):
    if not 8 <= len(prefix) <= _MAX_BYTES:
        return 0
    digest = sha256(prefix).digest()
    row = db.execute(
        "SELECT id,data FROM grid_prefixes WHERE digest=?", (digest,)
    ).fetchone()
    if row:
        if row[1] != prefix or not 1 <= row[0] <= _LIMIT:
            raise OSError("Invalid shared prefix")
        return row[0]
    # Keep the dictionary small even when every block has a distinct mask.
    last = db.execute("SELECT max(id) FROM grid_prefixes").fetchone()[0] or 0
    if last >= _LIMIT:
        return 0
    db.execute("INSERT INTO grid_prefixes VALUES(?,?,?)", (last + 1, prefix, digest))
    return last + 1


def _get(db, key):
    row = db.execute(
        "SELECT data,digest FROM grid_prefixes WHERE id=?", (key,)
    ).fetchone()
    if (
        not row
        or not isinstance(row[0], bytes)
        or not 8 <= len(row[0]) <= _MAX_BYTES
        or sha256(row[0]).digest() != row[1]
    ):
        raise OSError("Missing or corrupt shared prefix")
    return row[0]


def _video_prefix(video):
    # Native Annex B output begins with parameter sets and optional metadata.
    # Stop before the first slice. Unknown framing stays inline.
    pos = 0
    while pos <= _MAX_BYTES and video.startswith(_START, pos) and pos + 4 < len(video):
        if ((video[pos + 4] >> 1) & 63) < 32:
            return video[:pos]
        pos = video.find(_START, pos + 4, _MAX_BYTES + 4)
        if pos < 0:
            break
    return b""


def share(db, codec, payload):
    start, video, side = payload
    if type(video) is int:
        return payload
    prefix = _video_prefix(video)
    v = _intern(db, prefix)
    mask = b""
    if codec in _SPARSE:
        end = _MASK_LENGTH.size + _MASK_LENGTH.unpack_from(side)[0]
        mask = side[:end]
    m = _intern(db, mask)
    if not (v or m):
        return payload
    # Full HEVC starts with a zero byte. CPU-only blocks have empty video.
    body = video[len(prefix) :] if v else video
    return start, _TAG + bytes((v, m)) + body, side[len(mask) :] if m else side


def restore(db, video, side):
    if not video.startswith(_TAG):
        return video, side
    if len(video) < 3 or not isinstance(side, bytes):
        raise OSError("Truncated shared prefix reference")
    v, m = video[1:3]
    if not 1 <= max(v, m) <= _LIMIT:
        raise OSError("Invalid shared prefix reference")
    header = _get(db, v) if v else b""
    mask = _get(db, m) if m else b""
    return header + video[3:], mask + side
