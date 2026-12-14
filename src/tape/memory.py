"""A fixed-schema, single-writer timeline backed by seekable event pages."""

import json
from bisect import bisect_right
from hashlib import sha256

import zstandard as zstd

from .event_feed import ask_event, entry, match_event, resolve
from .event_pages import EventPages


class Memory:
    """Zero-based turns. One atomic commit per record() or record_many() call."""

    def __init__(self, path, *, read_only=False, cache_pages=4):
        self._store = EventPages(
            path, codec="seek", cache_pages=cache_pages, read_only=read_only
        )
        self.rows = self
        try:
            self._starts = list(self._store._seek)
            if self._store.last and (
                not self._starts
                or any(
                    author != "agent" or not tag.startswith("session:")
                    for author, tag in self._store.complete
                )
                or len(self._starts)
                != self._store.db.execute(
                    "SELECT count(*) FROM event_pages"
                ).fetchone()[0]
            ):
                raise ValueError("Expected a TAPE Memory archive")
        except Exception:
            self.close()
            raise

    def __len__(self):
        return self._store.last

    def recall(self, turn):
        """Return a detached [state, events] pair, compatible with Branch."""
        if type(turn) is not int or not 0 <= turn < len(self):
            raise IndexError(turn)
        start = self._starts[bisect_right(self._starts, turn + 1) - 1]
        data = json.loads(self._store.page(start)[2][turn + 1 - start])
        return [
            data["state"],
            [
                {
                    "action": data["action"]["type"],
                    "success": data["success"],
                    "outcome": data["outcome"],
                }
            ],
        ]

    __getitem__ = recall

    def record(self, action, state, *, outcome=None, success=True):
        """Commit one action and its complete post-state. Use record_many for compression."""
        return self.record_many([(action, state, outcome, success)])[0]

    def record_many(self, records):
        """Commit 1–64 (action, state, outcome, success) tuples in one seek page."""
        return self._append(records)

    def record_tool(self, action, state, output, *, success=True):
        """Atomically store exact UTF-8 output alongside a compact temporal event."""
        raw = output.encode("utf-8")
        handle = {
            "page_id": f"p_{len(self)}",
            "bytes": len(raw),
            "sha256": sha256(raw).hexdigest(),
        }
        return self._append([(action, state, handle, success)], raw)[0]

    def page_read(self, page_id):
        """Return the complete verified text for a tool output in this archive."""
        import re

        match = re.fullmatch(r"p_(0|[1-9][0-9]*)", page_id)
        if not match:
            raise ValueError("Expected a tool page ID")
        turn = int(match[1])
        handle = self.recall(turn)[1][0]["outcome"]
        if not isinstance(handle, dict) or handle.get("page_id") != page_id:
            raise KeyError(page_id)
        row = self._store.db.execute(
            "SELECT data FROM tool_outputs WHERE turn=?", (turn,)
        ).fetchone()
        if not row:
            raise KeyError(page_id)
        if zstd.frame_content_size(row[0]) != handle["bytes"]:
            raise ValueError("Wrong tool output length")
        raw = zstd.ZstdDecompressor().decompress(row[0], allow_extra_data=False)
        if sha256(raw).hexdigest() != handle["sha256"]:
            raise ValueError("Tool output checksum failed")
        return raw.decode("utf-8")

    def _append(self, records, tool_output=None):
        start = len(self)
        previous = self.recall(start - 1)[0] if start else None
        events = []
        for i, (action, state, outcome, success) in enumerate(records):
            if (
                i >= 64
                or not isinstance(state, dict)
                or type(success) is not bool
                or not isinstance(action, str)
            ):
                raise ValueError(
                    "Expected up to 64 named actions with JSON states and boolean outcomes"
                )
            events.append(
                entry(
                    "session",
                    start + i,
                    previous if previous is not None else state,
                    state,
                    {"type": action},
                    outcome,
                    success=success,
                )
            )
            previous = events[-1]["value"]["state"]
        self._store.append(events, author="agent", tool_output=tool_output)
        self._starts.append(start + 1)
        return list(range(start, len(self)))

    def schema(self):
        return {
            "turns": len(self),
            "actions": sorted(tag.split(":", 1)[1] for _, tag in self._store.complete),
            "fields": sorted(self.recall(0)[0]) if len(self) else [],
        }

    def locate(self, action, *, occurrence=None, success=None):
        """Find a zero-based action turn without choosing a state field."""
        row = match_event(
            self._store, "session", "agent", action, occurrence, success=success
        )
        if row["id"] != row["time_ms"] + 1:
            raise ValueError("Unexpected turn index")
        return row["time_ms"]

    def lookup(self, action, field, *, occurrence=None, side="after", success=None):
        """Use a one-based occurrence, or omit it for the latest matching action."""
        hit = resolve(
            self._store,
            "session",
            "agent",
            action,
            occurrence,
            field,
            side,
            success=success,
        )
        return self._project(hit)

    @staticmethod
    def _project(hit):
        if hit["tick"] == 0 and hit["side"] == "before":
            raise ValueError("No state precedes the initial record")
        return {
            "turn": hit["tick"],
            "action": hit["action"]["type"],
            "success": hit["success"],
            "side": hit["side"],
            "field": hit["field"],
            "value": hit["value"],
        }

    def ask(self, question, *, model):
        """Plan one temporal query. Only schema and question go to the supplied model."""
        info = self.schema()
        hit, tokens = ask_event(
            self._store,
            "session",
            "agent",
            question,
            fields=info["fields"],
            actions=info["actions"],
            model=model,
        )
        return self._project(hit), tokens

    def close(self):
        self._store.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
