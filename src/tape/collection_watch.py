"""Opt-in, pull-based change notifications for a trusted Studio MCP session."""

import asyncio
import math
from copy import deepcopy

from .peer import digest
from .record_pages import SnapshotChanged, fingerprint, read_collection


def _index(data):
    bench = data["tool"] == "bench_recall"
    entries = {}
    for row, citation in zip(data["records"], data["citations"], strict=True):
        # Address the locator, not its contents. Withdrawals carry only this key.
        key = digest([data["tool"], citation["arguments"]])
        entry = {"record": row, "citation": citation}
        if bench:
            for name in ("speaker_sources", "media_sources"):
                entry[name] = data[name].get(row["id"], {})
        entries[key] = (fingerprint(row, data if bench else None), entry)
    return entries


async def watch_collection(
    session, tool, *, scope="", as_of="", max_records=256, interval=30, timeout=60
):
    """Yield an initial snapshot and ordered changes. Keep iterating to poll.

    Treat invalidation or disconnect as loss of the entire local view. A
    concurrent change during paging triggers a new snapshot on the next poll.
    Other read failures propagate. No task survives closing the iterator.
    """
    for seconds in (interval, timeout):
        if (
            type(seconds) not in (float, int)
            or not math.isfinite(seconds)
            or seconds <= 0
        ):
            raise ValueError("Expected positive, finite seconds")
    previous = None
    prior = {}
    while True:
        current = None
        try:
            async with asyncio.timeout(timeout):
                current = await read_collection(
                    session,
                    tool,
                    scope=scope,
                    as_of=as_of,
                    max_records=max_records,
                    previous=previous,
                )
        except SnapshotChanged:
            previous = None
            prior = {}
            yield {"type": "invalidate"}
        else:
            if previous is None or current["snapshot"] != previous["snapshot"]:
                entries = _index(current)
                changed = {
                    key: value
                    for key, (mark, value) in entries.items()
                    if prior.get(key) != mark
                }
                event = {
                    "type": "snapshot" if previous is None else "delta",
                    "base": previous["snapshot"] if previous is not None else None,
                    "snapshot": current["snapshot"],
                    "upserts": changed,
                    "removed": [key for key in prior if key not in entries],
                    "order": list(entries),
                }
                prior = {k: pair[0] for k, pair in entries.items()}
                previous = current
                # The host may edit the delivered values while building its index.
                yield deepcopy(event)
                del event, entries, changed
            else:
                previous = current
        await asyncio.sleep(interval)
