"""Predict camera frames from one immutable, application-supplied world map."""

from contextlib import closing, nullcontext
from hashlib import sha256
from struct import pack

import numpy as np
import zstandard as zstd

from .grid import _unpack, _verified
from .observed_map import ObservedMap
from .vt_native import LiveEncoder

CODECS = ("terrain-motion", "terrain-zstd")


def _dimensions(h, w):
    if any(type(i) is not int or not 64 <= i <= 8192 or i % 64 for i in (h, w)):
        raise ValueError("Terrain dimensions must be multiples of 64 through 8192")


def validate(terrain):
    data = np.asarray(terrain)
    if data.ndim != 2 or data.dtype != np.uint8:
        raise ValueError("Supply a two-dimensional uint8 terrain map")
    _dimensions(*data.shape)
    return np.ascontiguousarray(data)


def _checksum(codec, h, w, digest):
    return sha256(codec.encode() + pack("<II", h, w) + digest).digest()


def store(db, codec, terrain):
    data = validate(terrain)
    h, w = data.shape
    mode = codec.removeprefix("terrain-")
    with (
        closing(LiveEncoder(w, h, quality=100))
        if mode == "motion"
        else nullcontext() as encoder
    ):
        ((video, side, digest),) = _verified(
            [0], data[None], None, 1, mode, 100, 3, encoder
        )
    db.execute("CREATE TABLE terrain(h,w,video,side,checksum)")
    db.execute(
        "INSERT INTO terrain VALUES(?,?,?,?,?)",
        (h, w, video, side, _checksum(codec, h, w, digest)),
    )


def load(db, codec):
    row = db.execute("SELECT * FROM terrain").fetchone()
    if not row:
        raise OSError("Missing terrain")
    h, w, video, side, checksum = row
    _dimensions(h, w)
    data = _unpack(video, side, (1, h, w), codec.removeprefix("terrain-"))[0]
    if _checksum(codec, h, w, sha256(data).digest()) != checksum:
        raise OSError("Invalid terrain")
    data.flags.writeable = False
    return data


def predict(terrain, shape, positions):
    """The map starts at (0, 0). Predict zero outside it and preserve all differences."""
    n, rows, cols, _ = positions.shape
    height, width = shape
    h, w = height // rows, width // cols
    th, tw = terrain.shape
    left, top = positions[..., 0], positions[..., 1]
    if (
        left.min() >= 0
        and top.min() >= 0
        and left.max() <= tw - w
        and top.max() <= th - h
    ):
        windows = np.lib.stride_tricks.sliding_window_view(terrain, (h, w))
        return windows[top, left].transpose(0, 1, 3, 2, 4).reshape(n, height, width)
    frames = np.zeros((n, height, width), dtype=np.uint8)
    for t, r, c in np.ndindex(n, rows, cols):
        x, y = map(int, positions[t, r, c])
        x0, x1 = max(0, x), min(tw, x + w)
        y0, y1 = max(0, y), min(th, y + h)
        if x0 < x1 and y0 < y1:
            dx, dy = c * w - x, r * h - y
            frames[t, dy + y0 : dy + y1, dx + x0 : dx + x1] = terrain[y0:y1, x0:x1]
    return frames


def encode(terrain, frames, positions):
    delta = (
        terrain.project(frames.shape[1:], positions, frames)
        if isinstance(terrain, ObservedMap)
        else predict(terrain, frames.shape[1:], positions)
    )
    delta ^= frames
    side = zstd.ZstdCompressor(level=3).compress(delta)
    del delta
    if not np.array_equal(decode(terrain, side, frames.shape, positions), frames):
        raise ValueError("Terrain reconstruction failed")
    return side


def decode(terrain, side, shape, positions):
    frames = (
        terrain.project(shape[1:], positions)
        if isinstance(terrain, ObservedMap)
        else predict(terrain, shape[1:], positions)
    )
    frames ^= _unpack(b"", side, shape, "zstd")
    return frames
