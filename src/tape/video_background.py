"""Single producer with immediate readback and a recoverable hardware encode queue."""

import json
import os
import stat
from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Condition, Thread
from time import monotonic

from .campaign import checked_row
from .video_events import EventDirectory
from .video_memory import GROUP, MAX_BATCH_GROUPS, WIDE_LIMIT, VideoJournal, VideoMemory


def pending_logs(video):
    """Recognize only files reserved for this particular archive."""
    logs = []
    for path in video.parent.iterdir():
        if path.name.startswith(video.name + ".") and path.name.endswith(".pending"):
            number = path.name[len(video.name) + 1 : -8]
            if len(number) == 16 and all(c in "0123456789abcdef" for c in number):
                try:
                    mode = path.lstat().st_mode
                except FileNotFoundError:
                    # A publisher can retire a log during enumeration.
                    continue
                if not stat.S_ISREG(mode):
                    raise ValueError("Expected a regular recovery file")
                logs.append((int(number, 16), path))
    return logs


def _read_group(source, group, stream_id, reader, published, directory):
    rows = []
    for line in source:
        if not line.endswith(b"\n"):
            # Interrupted append. No acknowledgment until newline is written.
            break
        digest, body = line[:-1].split(b" ", 1)
        if digest != sha256(body).hexdigest().encode():
            raise ValueError("Damaged recovery log")
        stream, number, raw = body.split(b" ", 2)
        identity = bytes.fromhex(stream.decode())
        stream_id = stream_id or identity
        turn = int(number)
        if len(identity) != 16 or identity != stream_id or turn // GROUP != group:
            raise ValueError("Wrong video recovery stream")
        if turn < published:
            if checked_row(*reader.recall(turn))[1].encode() != raw:
                raise ValueError("Conflicting published turn")
            continue
        if turn != published + len(rows):
            raise ValueError("Missing pending turn")
        row, encoded = checked_row(*json.loads(raw))
        if encoded.encode() != raw:
            raise ValueError("Invalid recovery record")
        rows.append(raw)
        directory = directory.extended(turn, *row)
    return stream_id, directory, rows


def _pin(path):
    # Pin the archive before collecting logs. A replacement can retire a log,
    # so retry if the pathname no longer points at the same open file.
    for _ in range(16):
        try:
            handle = path.open("rb")
        except FileNotFoundError:
            handle = nullcontext(None)
        with handle as archive:
            try:
                # Capture the newest (possibly partial) log first. All older
                # groups are already complete under the single-writer rule.
                logs = [
                    (group, log.read_bytes())
                    for group, log in sorted(pending_logs(path), reverse=True)
                ]
                if archive is None:
                    if path.exists():
                        continue
                    if not logs:
                        raise FileNotFoundError(path)
                    return None, logs
                if os.path.samestat(os.fstat(archive.fileno()), path.stat()):
                    return VideoMemory(os.dup(archive.fileno())), logs
            except FileNotFoundError:
                if archive is None and not path.exists() and not pending_logs(path):
                    raise
    raise BlockingIOError("Video changed during snapshot. Retry the read.")


class VideoSnapshot:
    """Read a fixed prefix of a live background recording without touching its logs."""

    verbatim = True

    def __init__(self, path):
        self.rows = self
        self._reader, logs = _pin(Path(path))
        self._closed = False
        self._tail = []
        try:
            self.published = len(self._reader) if self._reader is not None else 0
            self.stream = self._reader.stream if self.published else None
            directory = self._reader.event_directory if self.published else None
            if directory is None:
                directory = EventDirectory()
                for i in range(self.published):
                    directory.add(i, *self._reader.recall(i))
            else:
                directory.resume(self._reader)
            first = max(0, (self.published - MAX_BATCH_GROUPS * GROUP) // GROUP)
            for group, data in reversed(logs):
                if not first <= group <= len(self) // GROUP:
                    raise ValueError("Unexpected recovery group")
                self.stream, directory, rows = _read_group(
                    BytesIO(data), group, self.stream, self, len(self), directory
                )
                self._tail.extend(rows)
            self.event_directory = directory
        except BaseException:
            self.close()
            raise

    def __len__(self):
        return self.published + len(self._tail)

    def recall(self, turn):
        if self._closed:
            raise ValueError("Closed snapshot")
        if type(turn) is not int or not 0 <= turn < len(self):
            raise IndexError(turn)
        if turn < self.published:
            return self._reader.recall(turn)
        return json.loads(self._tail[turn - self.published])

    __getitem__ = recall

    def recall_many(self, turns):
        if self._closed:
            raise ValueError("Closed snapshot")
        turns = list(turns)
        for t in turns:
            if type(t) is not int or not 0 <= t < len(self):
                raise IndexError(t)
        old = [t for t in turns if t < self.published]
        archived = iter(self._reader.recall_many(old) if old else ())
        return [next(archived) if t < self.published else self.recall(t) for t in turns]

    def close(self):
        if not self._closed and self._reader is not None:
            self._reader.close()
        self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@dataclass(slots=True)
class _Batch:
    """One publication. Only the last turn's index is needed for the video."""

    rows: list[bytes]
    directory: EventDirectory
    deadline: float


class BackgroundVideo:
    """One owner thread. Only the worker accesses the journal after startup."""

    verbatim = True
    capacity = GROUP * 2

    def __init__(
        self,
        path,
        *,
        batch_ms=0,
        word_index=False,
        full_batches=False,
        batch_groups=2,
        centered=False,
        nibbles=False,
    ):
        if type(batch_ms) is not int or not 0 <= batch_ms <= 1000:
            raise ValueError("Expected an integer batch window of 0 to 1000 ms")
        if batch_ms and full_batches:
            raise ValueError("Choose either full batches or a timer")
        if type(batch_groups) is not int or not 1 <= batch_groups <= MAX_BATCH_GROUPS:
            raise ValueError(f"Expected 1 to {MAX_BATCH_GROUPS} groups per batch")
        if batch_groups != 2 and not full_batches:
            raise ValueError("Custom batch size requires full batches")
        self._batch_size = batch_groups * GROUP
        self._full_batches = full_batches
        self._window = batch_ms / 1000
        self._flush_to = 0
        if batch_ms or full_batches:
            # One publication in flight and a second one filling concurrently.
            self.capacity = 2 * self._batch_size
        self.path = Path(path)
        self.rows = self
        self._journal = journal = VideoJournal(
            path,
            indexed=True,
            word_index=word_index,
            centered=centered,
            nibbles=nibbles,
        )
        self._reader = None
        self._file = None
        self._error = None
        self._closed = False
        self._condition = Condition()
        self._queue = deque()
        self._recent = deque(maxlen=self.capacity)
        self.publications = 0
        self.peak_pending = 0
        self.stream = journal.reader.stream if len(journal) else None
        try:
            self._recover()
            self.stream = self.stream or os.urandom(16)
            self._size = self.published = len(journal)
            self.event_directory = journal.event_directory
            self._width = sum(
                len(journal.reader.cache[i]) + 1 for i in range(self._size % GROUP)
            )
            self._worker = Thread(target=self._run, name="tape-video", daemon=True)
            self._worker.start()
        except BaseException:
            journal.close()
            raise

    def _log(self, group):
        return self.path.with_name(f"{self.path.name}.{group:016x}.pending")

    def _recover(self):
        journal = self._journal
        # The crashed writer may have used a larger batch than this one.
        # A crash between atomic replacement and log cleanup can leave
        # every group covered by the most recent publication on disk.
        first = max(0, (len(journal) - MAX_BATCH_GROUPS * GROUP) // GROUP)
        logs = pending_logs(self.path)
        for group, path in sorted(logs):
            if not first <= group <= len(journal) // GROUP:
                raise ValueError("Unexpected recovery group")
            directory = journal.event_directory
            with path.open("rb") as source:
                self.stream, directory, rows = _read_group(
                    source, group, self.stream, journal, len(journal), directory
                )
            if rows:
                journal._record_chunk(rows, directory, self.stream)
            path.unlink()

    def __len__(self):
        return self._size

    def recall(self, turn):
        if self._closed:
            raise ValueError("Closed video")
        if type(turn) is not int or not 0 <= turn < self._size:
            raise IndexError(turn)
        age = self._size - turn
        if age <= len(self._recent):
            return json.loads(self._recent[-age])
        return self._archive(turn).recall(turn)

    def _archive(self, turn):
        if self._reader is None or turn >= len(self._reader):
            if self._reader is not None:
                self._reader.close()
            self._reader = VideoMemory(self.path)
            if self._reader.stream != self.stream:
                raise ValueError("Replaced video stream")
        return self._reader

    def recall_many(self, turns):
        if self._closed:
            raise ValueError("Closed video")
        turns = list(turns)
        cutoff = self._size - len(self._recent)
        archive = []
        for turn in turns:
            if type(turn) is not int or not 0 <= turn < self._size:
                raise IndexError(turn)
            if turn < cutoff:
                archive.append(turn)
        old = (
            iter(self._archive(max(archive)).recall_many(archive))
            if archive
            else iter(())
        )
        return [next(old) if t < cutoff else self.recall(t) for t in turns]

    __getitem__ = recall

    def _check(self):
        if self._error is not None:
            raise RuntimeError(
                "Video publication failed. Reopen to recover pending turns."
            ) from self._error
        if self._closed:
            raise ValueError("Closed video")

    def record(self, state, events):
        row, text = checked_row(state, events)
        raw = text.encode()
        turn = self._size
        width = (self._width if turn % GROUP else 0) + len(raw)
        if width > WIDE_LIMIT:
            raise ValueError("Video group too large")
        directory = self.event_directory.extended(turn, *row)
        body = f"{self.stream.hex()} {turn} ".encode() + raw
        line = sha256(body).hexdigest().encode() + b" " + body + b"\n"
        with self._condition:
            self._condition.wait_for(
                lambda: (
                    self._error or self._closed or turn - self.published < self.capacity
                )
            )
            self._check()
            try:
                if self._file is None:
                    fd = os.open(
                        self._log(turn // GROUP),
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                        0o600,
                    )
                    self._file = os.fdopen(fd, "wb", buffering=0)
                if self._file.write(line) != len(line):
                    raise OSError("Short recovery write")
                if (turn + 1) % GROUP == 0:
                    self._file.close()
                    self._file = None
            except BaseException as exc:
                self._error = exc
                self._condition.notify_all()
                raise
            self._width = width + 1
            self.event_directory = directory
            self._recent.append(raw)
            self._size += 1
            self.peak_pending = max(self.peak_pending, self._size - self.published)
            if not self._queue or len(self._queue[-1].rows) == self._batch_size:
                # Measure the deadline from the first row, even if another
                # batch is still waiting for the worker.
                deadline = monotonic() + self._window if self._window else 0
                self._queue.append(_Batch([raw], directory, deadline))
                self._condition.notify_all()
            else:
                batch = self._queue[-1]
                batch.rows.append(raw)
                batch.directory = directory
                if len(batch.rows) == self._batch_size:
                    self._condition.notify_all()

    def _run(self):
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(
                        lambda: self._closed or self._queue or self._error
                    )
                    if self._error or not self._queue:
                        return
                    if self._window or self._full_batches:
                        self._condition.wait_for(
                            lambda: (
                                self._closed
                                or self._error
                                or self._flush_to > self.published
                                or len(self._queue[0].rows) == self._batch_size
                            ),
                            timeout=None
                            if self._full_batches
                            else max(0, self._queue[0].deadline - monotonic()),
                        )
                        if self._error:
                            return
                    # Detach before encoding so the producer can only append
                    # to the next batch while this directory is being read.
                    batch = self._queue.popleft()
                end = self.published + len(batch.rows)
                self._journal._record_chunk(batch.rows, batch.directory, self.stream)
                del batch
                for group in range(self.published // GROUP, end // GROUP):
                    self._log(group).unlink()
                with self._condition:
                    self.publications += 1
                    self.published = end
                    self._condition.notify_all()
        except BaseException as exc:  # noqa: BLE001 - propagate all worker exits to the owner
            with self._condition:
                self._error = exc
                self._condition.notify_all()

    def flush(self):
        with self._condition:
            self._flush_to = self._size
            self._condition.notify_all()
            self._condition.wait_for(
                lambda: self._error or self.published == self._size
            )
            self._check()

    def close(self):
        if self._closed:
            return
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        self._worker.join()
        try:
            if self._file is not None:
                self._file.close()
                if self._error is None:
                    self._log(self._size // GROUP).unlink()
            if self._error is not None:
                raise RuntimeError(
                    "Video publication failed. Reopen to recover pending turns."
                ) from self._error
        finally:
            if self._reader:
                self._reader.close()
            self._journal.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
