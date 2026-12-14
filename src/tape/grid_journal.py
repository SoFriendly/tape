"""One durable transaction per batch of world state, events and camera frames."""

import sqlite3
from concurrent.futures import Future, ThreadPoolExecutor, wait
from copy import deepcopy
from pathlib import Path

import numpy as np

from . import observed_map
from . import terrain as maps
from .campaign import checked_row
from .grid import _LIMIT, _MOTION, _SPARSE
from .grid_stream import _JOURNAL, _create_grid, _encode, _GridView, _insert, _settings
from .journal import Journal
from .vt_native import LiveEncoder


class GridJournal(Journal):
    """Single owner. Use journal.grid for point queries or GridFollower for other readers.

    With parallel=True, sparse multi-turn appends overlap grid encoding with
    journal indexing. All SQLite work stays on the caller's thread. Each append
    waits for verification and commit before returning. With group_refs=True,
    adjacent single-frame references share an index row across commits.
    """

    _application = _JOURNAL
    _record_interval = 1
    _compact_refs = False

    def __init__(
        self,
        path,
        shape,
        layout=(1, 1),
        *,
        codec="motion",
        observe=None,
        terrain=None,
        parallel=False,
        group_refs=False,
        page_size=None,
    ):
        if terrain is not None and codec not in maps.CODECS:
            raise ValueError("Use terrain-motion or terrain-zstd with terrain")
        self._initial = maps.validate(terrain) if terrain is not None else None
        self.observe = observe
        self.settings = _settings(*shape, *layout, codec)
        self._video = None
        self.parallel = parallel
        self._group_refs = group_refs
        self._worker = None
        super().__init__(path, codec="zstd", page_size=page_size)
        try:
            self.grid = _GridView(self.db)
            if self.grid.settings != self.settings:
                raise ValueError("Grid journal configuration mismatch")
            if self._initial is not None and not np.array_equal(
                self.grid._terrain, self._initial
            ):
                raise ValueError("Terrain does not match existing journal")
            self._initial = None
            if len(self.grid) != self.size:
                raise ValueError("Incomplete grid journal")
        except BaseException:
            self.close()
            raise

    def _initialize(self):
        if self.settings[-1] in maps.CODECS:
            maps.store(self.db, self.settings[-1], self._initial)
        if self.settings[-1] in observed_map.CODECS:
            observed_map.create(self.db, self.settings[-1])
        _create_grid(self.db, self.settings, journal=True)
        condition = " WHERE digest IS NOT NULL" if self._group_refs else ""
        self.db.execute(
            "CREATE INDEX grid_digests ON grid_blocks(digest,n)" + condition
        )

    def record(self, state, events):
        """Capture the resulting state for a single interactive action."""
        if self.observe is None:
            raise ValueError("Use append or supply an observation callback")
        frame, positions = self._capture(state, events)
        self._publish([(state, events)], [frame], [positions], interactive=True)

    def _capture(self, state, events):
        return self.observe(self.size, deepcopy(state), deepcopy(events))

    def append(self, rows, frames, origins):
        """Publish one to 64 turns and return the zero-based first turn."""
        return self._publish(rows, frames, origins, interactive=False)

    def _publish(self, rows, frames, origins, *, interactive):
        if (
            not 1 <= len(rows) <= 64
            or len(rows) != len(frames)
            or len(rows) != len(origins)
        ):
            raise ValueError("Expected one state and event list per frame")
        if len(rows) * self.settings[0] * self.settings[1] > _LIMIT:
            raise ValueError("Reduce the batch size")
        batch = []
        for state, events in rows:
            row, serialized = checked_row(state, events)
            batch.append(row)
        if self.tail and not interactive:
            self.flush()
        pending = interactive and len(self.tail) + 1 < self._record_interval
        start = self.size
        if self.settings[-1] in _MOTION and self._video is None:
            self._video = LiveEncoder(self.settings[1], self.settings[0], quality=100)
        if (
            self.parallel
            and len(rows) > 1
            and self.settings[-1] in _SPARSE
            and self._worker is None
        ):
            self._worker = ThreadPoolExecutor(max_workers=1)
        learning = self.settings[-1] in observed_map.CODECS
        blocks = None if learning else self._blocks(start, frames, origins)
        try:
            with self.db:
                self._lock()
                if len(self.grid) != start:
                    raise RuntimeError("Inconsistent grid journal")
                if learning:
                    previous = self.grid._terrain.version
                    self.grid._terrain.refresh()
                    if self.grid._terrain.version != previous:
                        self.grid.cached = None
                        if self.grid._source_cache is not None:
                            self.grid._source_cache.clear()
                    blocks = self._blocks(start, frames, origins)
                    self.grid._terrain.flush()
                paths = self._index_rows(batch)
                if interactive:
                    self._stage(batch[0], not pending, serialized)
                else:
                    self._seal(batch)
                for block in blocks:
                    if isinstance(block, Future):
                        block = block.result()
                    _insert(
                        self.db,
                        self.grid.table,
                        block,
                        compact=self._compact_refs,
                        group_refs=self._group_refs,
                        shared_codec=self.grid.shared_codec,
                    )
                self.db.execute("UPDATE campaign SET size=size+?", (len(batch),))
        except BaseException:
            # Even on an early SQL error, finish the outstanding read of
            # caller-owned frames before returning control or reusing hardware.
            if self._worker is not None:
                wait([b for b in blocks if isinstance(b, Future)])
            if learning:
                self.grid._terrain.discard()
            raise
        self._remember_paths(paths)
        if pending:
            self.tail.append(batch[0])
        else:
            self.tail = []
        self.size += len(batch)
        return start

    def _blocks(self, start, frames, origins):
        # Reference-predicted frames do not depend on their neighbors. Bound
        # uncached seeks to about 1 MiB, or a single larger composite frame.
        interval = len(frames)
        if self.settings[-1] in maps.CODECS + observed_map.CODECS:
            interval = max(1, (1 << 20) // (self.settings[0] * self.settings[1]))
        return [
            _encode(
                self.settings,
                self._video,
                start + i,
                frames[i : i + interval],
                origins[i : i + interval],
                reuse=self.grid,
                shared=self.grid.shared_codec is not None,
                worker=self._worker if len(frames) > 1 else None,
            )
            for i in range(0, len(frames), interval)
        ]

    def close(self):
        if hasattr(self, "grid"):
            self.grid.clear_points()
            self.grid.clear_frames()
        if hasattr(self, "grid") and self.grid.codec in observed_map.CODECS:
            self.grid._terrain.close()
        if self._worker is not None:
            self._worker.shutdown()
            self._worker = None
        if self._video is not None:
            self._video.close()
            self._video = None
        super().close()


class GridSnapshot(Journal):
    """Pin one committed version of both history and cameras until close."""

    _application = _JOURNAL

    def _connect(self, path):
        db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            db.execute("BEGIN")
            if db.execute("PRAGMA application_id").fetchone()[0] != self._application:
                raise ValueError("Expected a grid journal")
            return db
        except BaseException:
            db.close()
            raise

    def __init__(self, path):
        super().__init__(path, codec="zstd")
        try:
            self.grid = _GridView(self.db)
            if len(self.grid) != self.size:
                raise ValueError("Incomplete grid journal")
        except BaseException:
            self.close()
            raise

    def record(self, state, events):
        raise TypeError("Grid snapshots are read-only")

    def flush(self):
        """A snapshot never seals pending turns on context exit."""

    def close(self):
        if hasattr(self, "grid"):
            self.grid.clear_points()
            self.grid.clear_frames()
            if self.grid.codec in observed_map.CODECS:
                self.grid._terrain.close()
        super().close()
