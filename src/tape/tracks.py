"""Stable entity slots for indexed grids and live journal observations."""

from operator import index

import numpy as np

SIDE = 64
CAPACITY = SIDE * SIDE
SHAPE = (3 * SIDE, SIDE)


def frame(entities):
    """Pack one row per persistent entity ID, with columns x, y, class.

    Zero class means absent and requires zero coordinates. Never recycle an ID
    for a different entity. Unused trailing IDs are absent.
    """
    values = np.asarray(entities)
    if (
        values.ndim != 2
        or values.shape[1] != 3
        or len(values) > CAPACITY
        or values.dtype.kind not in "iu"
        or np.any(values > 255)
        or np.any(values < 0)
        or np.any(values[values[:, 2] == 0, :2])
    ):
        raise ValueError("Expected up to 4096 byte triples with absent rows all zero")
    planes = np.zeros((3, CAPACITY), np.uint8)
    planes[:, : len(values)] = values.T
    return planes.reshape(SHAPE)


def entities_at(reader, turn, *, offset=0):
    """Return an independent array of all (x, y, class) rows at this turn."""
    image = reader.recall(index(turn))
    offset = index(offset)
    if (
        offset < 0
        or image.shape != (offset + SHAPE[0], SIDE)
        or image.dtype != np.uint8
    ):
        raise ValueError("Expected a track frame")
    return image[offset:].reshape(3, CAPACITY).T.copy()


def entity_at(reader, entity, turn, *, offset=0):
    """Look up a stable ID, returning None for absence."""
    slot = index(entity)
    if not 0 <= slot < CAPACITY:
        raise IndexError(slot)
    x, y, kind = entities_at(reader, turn, offset=offset)[slot]
    return (int(x), int(y), int(kind)) if kind else None


def trajectory(grid, entities, start=0, stop=None, *, offset=0):
    """Read [start, stop) from a live grid or snapshot into (turn, ID, x/y/class).

    IDs follow the caller's order. Absent slots have three zero bytes.
    The result is independent of the reader and never retains full frames.
    """
    ids = tuple(index(i) for i in entities)
    if not ids or min(ids) < 0 or max(ids) >= CAPACITY:
        raise ValueError("Expected at least one valid track ID")
    offset = index(offset)
    if offset < 0 or grid.shape != (offset + SHAPE[0], SIDE):
        raise ValueError("Expected a track frame")
    size = len(grid)
    start = index(start)
    stop = size if stop is None else index(stop)
    if not 0 <= start <= stop <= size:
        raise IndexError((start, stop))
    result = np.empty((stop - start, len(ids), 3), np.uint8)
    if start == stop:
        return result
    end = stop
    for first, frames in grid._scan_frames(start, stop):
        lo = max(first, start)
        if not lo < end <= first + len(frames):
            raise OSError("Noncontiguous track frames")
        planes = frames[lo - first : end - first, offset:].reshape(
            end - lo, 3, CAPACITY
        )
        result[lo - start : end - start] = planes[:, :, ids].transpose(0, 2, 1)
        end = lo
    if end != start:
        raise OSError("Incomplete track history")
    return result
