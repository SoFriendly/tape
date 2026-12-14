"""TAPE • Temporal Agent Persistence Engine."""

from hashlib import sha256
from pathlib import Path

import numpy as np

from .branch import Branch as Branch, Forecast as Forecast
from .memory import Memory as Memory
from .recording import Recorder as Recorder
from .personal import Personal as Personal
from .pager import ToolPager as ToolPager
from .visual_track import VisualTrack as VisualTrack
from .live import LiveTape as LiveTape
from .vt_native import vt_decode_y10, vt_encode_y10


def _decode(stream, shape, maximum):
    count, height, width = shape
    frames = vt_decode_y10(stream, expected_frames=count, height=height, width=width)
    table = np.rint(np.arange(1024) / 511.5 * maximum).clip(0, maximum).astype(np.uint8)
    return table[frames]


class Tape:
    """An append-only sequence of 2D uint8 grids with zero-based turns."""

    def __init__(self, max_value=5):
        if not isinstance(max_value, int) or not 1 <= max_value <= 255:
            raise ValueError("max_value must be an integer from 1 to 255")
        self._maximum = max_value
        self._states = []

    def __len__(self):
        return len(self._states)

    def record(self, state):
        grid = np.asarray(state)
        if grid.ndim != 2 or min(grid.shape) < 64 or any(d % 64 for d in grid.shape):
            raise ValueError("Grid dimensions must be positive multiples of 64")
        if self._states and grid.shape != self._states[0].shape:
            raise ValueError("Grid shape changed")
        if grid.dtype.kind not in 'ui' or grid.min() < 0 or grid.max() > self._maximum:
            raise ValueError(f"Expected integer labels from 0 to {self._maximum}")
        self._states.append(grid.astype(np.uint8, order="C", copy=True))

    def recall(self, turn):
        if not 0 <= turn < len(self):
            raise IndexError(turn)
        return self._states[turn].copy()

    def rewind(self, turns):
        """Return a snapshot this many turns before the latest one."""
        return self.recall(len(self) - 1 - turns)

    def replay(self, start=0, end=None):
        """Yield copies over a half-open interval."""
        for turn in range(*slice(start, end).indices(len(self))):
            yield self.recall(turn)

    def save_indexed(
        self, path, *, codec="hevc", interval=100, quality=90, level=9, origins=None
    ):
        """Write independently verified blocks for random access via Tape.open."""
        from .grid import write_grid

        write_grid(
            path,
            self._states,
            self._maximum,
            codec=codec,
            interval=interval,
            quality=quality,
            level=level,
            origins=origins,
        )

    @staticmethod
    def open(path):
        """Open an indexed grid without decoding the trajectory."""
        from .grid import GridReader
        return GridReader(path)

    def save(self, path, *, quality=90, keyframe_interval=100):
        """Verify every discrete label before opening the destination."""
        if not self._states:
            raise ValueError("Cannot save an empty tape")
        if not 1 <= quality <= 100 or keyframe_interval < 1:
            raise ValueError("Invalid quality or keyframe interval")
        shape = (len(self), *self._states[0].shape)
        frames = np.empty(shape, dtype=np.uint16)
        levels = np.rint(np.arange(self._maximum + 1, dtype=np.float32)
                         / self._maximum * 511.5).astype(np.uint16)
        for i, state in enumerate(self._states):
            frames[i] = levels[state]
        flags = np.zeros(len(self), dtype=np.uint8)
        flags[::keyframe_interval] = 1
        stream = vt_encode_y10(frames, quality=quality, keyframe_flags=flags)
        del frames
        restored = _decode(stream, shape, self._maximum)
        for i, state in enumerate(self._states):
            if not np.array_equal(state, restored[i]):
                raise ValueError(f"HEVC changed labels at turn {i}. Try higher quality or fewer labels.")
        with Path(path).open("wb") as output:
            np.savez(output, version=1, maximum=self._maximum, shape=shape,
                     hevc=np.frombuffer(stream, dtype=np.uint8), digest=sha256(restored).hexdigest())

    @classmethod
    def load(cls, path):
        """Decode once and retain the verified uint8 states for subsequent queries."""
        with np.load(path, allow_pickle=False) as data:
            if data["version"].item() != 1:
                raise ValueError("Unsupported tape version")
            tape = cls(data["maximum"].item())
            shape = tuple(map(int, data["shape"]))
            states = _decode(data["hevc"].tobytes(), shape, tape._maximum)
            if sha256(states).hexdigest() != data["digest"].item():
                raise ValueError("Decoded states failed verification")
            tape._states = list(states)
            return tape
