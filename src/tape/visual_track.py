"""Dense visual evidence for a completed, immutable event archive."""

import json
import os
import sqlite3
from contextlib import closing
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory

from .event_pages import EventPages
from .live import _FULL, LiveTape, _box, _unpack_zstd, _verify


def _identity(path):
    # Binding is to one closed SQLite file, never an uncheckpointed WAL.
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("Close the archive before attaching or reading evidence")
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


class VisualTrack:
    """Read a host-selected sidecar. Reuse on a frozen archive to hash it once."""

    def __init__(self, archive, path):
        self.archive = Path(archive).resolve()
        self.path = Path(path).resolve()
        self._stamp = _identity(self.archive)
        with self.archive.open("rb") as f:
            self.digest = file_digest(f, "sha256").hexdigest()
        with closing(EventPages(self.archive, codec="seek", read_only=True)) as pages:
            self.turns = pages.last
            if (
                pages.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='bell_pending'"
                ).fetchone()
                and pages.db.execute("SELECT 1 FROM bell_pending LIMIT 1").fetchone()
            ):
                raise ValueError("Seal the pending turns before attaching evidence")
        self._check()

    def _check(self):
        if _identity(self.archive) != self._stamp:
            raise ValueError("Archive changed, reopen its visual track")

    def picture(self, turn, *, box=None, require_lossless=False):
        """Verify the archive binding and position before decoding a single picture."""
        if type(turn) is not int or not 0 <= turn < self.turns:
            raise IndexError(turn)
        if type(require_lossless) is not bool:
            raise ValueError("Expected a boolean lossless requirement")
        bounds = _FULL if box is None else _box(box)
        self._check()
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(
                """
                SELECT c.data,c.digest,c.count,p.position,p.clip,m.time_ms,
                       m.digest,m.frame,s.data,s.count,s.codec
                FROM pictures p JOIN clips c ON c.id=p.clip
                JOIN memories m ON m.id=p.id AND m.segment=p.clip
                JOIN segments s ON s.id=m.segment WHERE p.id=?
            """,
                (turn + 1,),
            ).fetchone()
        if not row:
            raise KeyError(turn)
        _, _, n, pos, end, tick, digest, slot, data, count, codec = row
        if not (
            codec == "zstd"
            and count == n
            and 0 <= pos == slot < n <= 64
            and end - n + pos == tick == turn
        ):
            raise ValueError("Visual evidence position mismatch")
        raw = _unpack_zstd(data, n)[pos]
        _verify(raw, digest)
        if json.loads(raw) != {"turn": turn, "sha256": self.digest}:
            raise ValueError("Visual evidence belongs to another archive or turn")
        image = LiveTape._decode_picture(row[:4], bounds, require_lossless)
        self._check()
        return image

    def write(self, frames, *, codec="hevc", batch_size=16, exact_box=None):
        """Attach one 960×576 RGB image per turn. Publish only a complete new file."""
        if self.path.exists():
            raise FileExistsError(self.path)
        self._check()
        with TemporaryDirectory(dir=self.path.parent) as temp:
            staged = Path(temp) / "track.db"
            with LiveTape(
                staged,
                codec="hybrid" if codec == "hevc" else "zstd",
                batch_size=batch_size,
                exact_box=exact_box,
                max_segments=None,
            ) as tape:
                batch = []
                count = 0
                for turn, frame in enumerate(frames):
                    if turn >= self.turns:
                        raise ValueError("Too many visual frames")
                    batch.append(
                        (turn, {"turn": turn, "sha256": self.digest}, ["screen"], frame)
                    )
                    count += 1
                    if len(batch) == batch_size or count == self.turns:
                        tape.put_clip(batch, agent="visual", picture_codec=codec)
                        batch = []
                if not count or count != self.turns:
                    raise ValueError("Expected one visual frame per turn")
            self._check()
            os.link(staged, self.path)
