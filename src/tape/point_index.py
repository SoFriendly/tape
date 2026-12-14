"""Optional point reads from verified map blocks without retaining decoded frames."""

from array import array
from bisect import bisect_left, bisect_right
from sys import getsizeof

import numpy as np

from . import terrain
from .observed_map import SIDE, ObservedMap


class PointIndex:
    """Store actual labels only where they differ from the immutable reference."""

    def __init__(self, shape, layout):
        self.rows, self.cols = layout
        self.height, self.width = shape
        self.h, self.w = self.height // self.rows, self.width // self.cols
        self.starts = array("Q")
        self.pages = []
        self.length = 0
        self.retained = 0

    def append(self, reference, frames, positions):
        if isinstance(reference, ObservedMap):
            base = reference.project(frames.shape[1:], positions)
        else:
            base = terrain.predict(reference, frames.shape[1:], positions)
        np.bitwise_xor(base, frames, out=base)
        if np.count_nonzero(base) * 5 >= frames.size:
            # A dense block costs less as raw bytes than offsets and labels.
            changed = None
            values = frames.tobytes()
        else:
            offsets = np.flatnonzero(base)
            changed = array("I")
            changed.frombytes(offsets.astype(np.uint32).tobytes())
            values = frames.ravel()[offsets].tobytes()
        origins = array("i")
        origins.frombytes(positions.astype(np.int32, copy=False).tobytes())
        page = (origins, changed, values)
        self.retained += getsizeof(page) + sum(getsizeof(x) for x in page)
        self.starts.append(self.length)
        self.pages.append(page)
        self.length += len(frames)

    def size_bytes(self):
        return (
            self.retained
            + getsizeof(self.starts)
            + getsizeof(self.pages)
            + getsizeof(self)
            + getsizeof(vars(self))
        )

    def _label(self, reference, x, y, changed, values, offset):
        if changed is None:
            return values[offset]
        i = bisect_left(changed, offset)
        if i < len(changed) and changed[i] == offset:
            return values[i]
        if isinstance(reference, ObservedMap):
            tile, mask = reference._tile((x // SIDE, y // SIDE), False)
            if not mask[y % SIDE, x % SIDE]:
                raise OSError("Missing observation reference")
            return int(tile[y % SIDE, x % SIDE])
        if 0 <= y < reference.shape[0] and 0 <= x < reference.shape[1]:
            return int(reference[y, x])
        return 0

    def single(self, reference, x, y, turn):
        """Single-camera fast path for a known indexed turn."""
        i = bisect_right(self.starts, turn) - 1
        origins, changed, values = self.pages[i]
        t = turn - self.starts[i]
        dx, dy = x - origins[t * 2], y - origins[t * 2 + 1]
        if not (0 <= dx < self.w and 0 <= dy < self.h):
            return None
        offset = (t * self.h + dy) * self.w + dx
        return turn, self._label(reference, x, y, changed, values, offset)

    def reports(self, reference, x, y, turn, allowed):
        i = bisect_right(self.starts, turn) - 1
        origins, changed, values = self.pages[i]
        t = turn - self.starts[i]
        reports = {}
        for r in range(self.rows):
            for c in range(self.cols):
                if allowed is not None and not allowed[r, c]:
                    continue
                j = 2 * ((t * self.rows + r) * self.cols + c)
                dx, dy = x - origins[j], y - origins[j + 1]
                if 0 <= dx < self.w and 0 <= dy < self.h:
                    offset = (
                        (t * self.height + r * self.h + dy) * self.width
                        + c * self.w
                        + dx
                    )
                    reports[r, c] = self._label(
                        reference, x, y, changed, values, offset
                    )
        return (turn, reports) if reports else None
