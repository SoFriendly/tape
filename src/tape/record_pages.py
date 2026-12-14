"""Question-free record pages. A continuation checks current access on each call."""

import re
from copy import deepcopy

from .peer import digest


def validate(records, offset, snapshot, *, filtered, fingerprints=False):
    if (
        type(records) is not bool
        or type(fingerprints) is not bool
        or (fingerprints and (not records or offset or snapshot))
        or type(offset) is not int
        or offset < 0
        or not isinstance(snapshot, str)
        or (offset and not snapshot)
        or (not records and (offset or snapshot))
        or (records and filtered)
    ):
        raise ValueError("Use records alone and follow the returned next arguments")


def fingerprint(row, attachments=None):
    if attachments is None:
        # The peer sync timestamp can advance independently of approved content.
        return digest(row | {"peer_snapshot": None} if "peer_snapshot" in row else row)
    return digest(
        [
            row,
            *(
                attachments.get(k, {}).get(row["id"])
                for k in ("speaker_sources", "media_sources")
            ),
        ]
    )


def page(arguments, state, total, offset, expected, read, *, fingerprints=False):
    """Hash the visible state, never hold a server-side copy across requests."""
    token = digest([arguments, state])
    if expected and token != expected:
        return {"status": "snapshot_changed", "restart": True}
    if fingerprints:
        return {
            **arguments,
            "snapshot": token,
            "total": total,
            "fingerprints": [fingerprint(read(i)) for i in range(total)],
        }
    end = min(total, offset + 4)
    return {
        **arguments,
        "records": [read(i) for i in range(offset, end)],
        "total": total,
        "snapshot": token,
        "next": (
            {**arguments, "records": True, "offset": end, "snapshot": token}
            if end < total
            else None
        ),
    }


class SnapshotChanged(RuntimeError):
    """A collection changed during a read. Discard any cached copy."""


async def _request(session, tool, args):
    result = await session.call_tool(tool, dict(args))
    data = result.structuredContent
    if result.isError or not isinstance(data, dict) or data.get("unavailable"):
        raise RuntimeError("Collection unavailable")
    if data.get("restart"):
        raise SnapshotChanged("Collection changed. Reopen it before use.")
    return data


def _cached_page(base, cached, hashes, start, token, old):
    wanted = hashes[start : start + 4]
    if any(key not in cached for key in wanted):
        return None
    rows = [cached[key] for key in wanted]
    end = start + len(rows)
    data = {
        **base,
        "snapshot": token,
        "total": len(hashes),
        "next": base | {"snapshot": token, "offset": end}
        if end < len(hashes)
        else None,
    }
    if old["tool"] == "bench_recall":
        data["findings"] = rows
        for field in ("speaker_sources", "media_sources"):
            data[field] = {
                r["id"]: old[field][r["id"]]
                for r in rows
                if r["id"] in old.get(field, {})
            }
    else:
        data["records"] = rows
    return data


async def read_collection(
    session, tool, *, scope="", as_of="", max_records=256, previous=None
):
    """Read a small collection from a trusted MCP session, without ranking or caching.

    Pass a prior result from this trusted session to reuse unchanged rows.
    Returns only after a consistent final page. No retries or partial delivery.
    The client specifies the tool and scope. Never dispatch server-supplied commands.
    """
    from .citations import sources

    if (
        tool not in ("approved_recall", "drive_recall", "bench_recall")
        or not isinstance(scope, str)
        or (not scope.strip() if tool != "bench_recall" else scope != "")
        or not isinstance(as_of, str)
        or (as_of and tool != "approved_recall")
        or type(max_records) is not int
        or max_records < 1
    ):
        raise ValueError("Invalid collection or scope")
    base = {"records": True}
    if scope:
        base["scope"] = scope
    if as_of:
        base["as_of"] = as_of
    args = base
    token = None
    total = None
    rows = []
    refs = []
    seen = set()
    media = {}
    speakers = {}
    bench = tool == "bench_recall"
    hashes = None
    cached = {}
    if previous is not None:
        if not isinstance(previous, dict) or previous.get("tool") != tool:
            raise ValueError("Different collection")
        info = await _request(session, tool, base | {"fingerprints": True})
        token = info.get("snapshot")
        total = info.get("total")
        hashes = info.get("fingerprints")
        if (
            not isinstance(token, str)
            or not token
            or type(total) is not int
            or not 0 <= total <= max_records
            or info.get("scope", "") != scope
            or info.get("as_of", "") != as_of
            or not isinstance(hashes, list)
            or len(hashes) != total
            or any(
                not isinstance(h, str) or not re.fullmatch("[a-f0-9]{64}", h)
                for h in hashes
            )
            or len(set(hashes)) != total
        ):
            raise ValueError("Invalid collection fingerprints")
        if (
            not isinstance(previous.get("records"), list)
            or len(previous["records"]) > max_records
        ):
            raise ValueError("Invalid prior collection")
        old = deepcopy(previous)
        for row in old["records"]:
            key = fingerprint(row, old if bench else None)
            if not bench and "peer_snapshot" in row:
                if "peer_snapshot" not in info:
                    continue
                row["peer_snapshot"] = info["peer_snapshot"]
            cached[key] = row
        args = base | {"offset": 0, "snapshot": token}
    while True:
        data = (
            None
            if hashes is None
            else _cached_page(base, cached, hashes, len(rows), token, old)
        )
        if data is None:
            data = await _request(session, tool, args)
        if token is not None and (
            data.get("snapshot") != token or data.get("total") != total
        ):
            raise SnapshotChanged("Collection changed. Reopen it before use.")
        token = data.get("snapshot")
        total = data.get("total")
        batch = data.get("findings" if tool == "bench_recall" else "records")
        if (
            not isinstance(token, str)
            or not token
            or type(total) is not int
            or total < 0
            or data.get("scope", "") != scope
            or data.get("as_of", "") != as_of
            or not isinstance(batch, list)
            or len(batch) > 4
            or any(not isinstance(row, dict) for row in batch)
            or len(rows) + len(batch) > total
            or (not batch and total)
        ):
            raise ValueError("Inconsistent record page")
        if total > max_records:
            raise ValueError("Collection exceeds max_records")
        if (
            hashes is not None
            and [fingerprint(row, data if bench else None) for row in batch]
            != hashes[len(rows) : len(rows) + len(batch)]
        ):
            raise SnapshotChanged("Record content changed during refresh")
        locators = sources(tool, data)
        if len(locators) != len(batch):
            raise ValueError("Missing record citations")
        for ref in locators:
            locator = ref["arguments"]
            if locator.get("scope", "") != scope or locator.get("as_of", "") != as_of:
                raise ValueError("Out-of-scope citation")
            key = digest(locator)
            if key in seen:
                raise ValueError("Repeated record")
            seen.add(key)
        rows.extend(batch)
        refs.extend(locators)
        if bench:
            ids = {r["id"] for r in batch}
            for field in ("speaker_sources", "media_sources"):
                mapping = data.get(field, {})
                if not isinstance(mapping, dict) or not mapping.keys() <= ids:
                    raise ValueError("Attachment outside the record page")
            media.update(data.get("media_sources", {}))
            speakers.update(data.get("speaker_sources", {}))
        args = (
            base | {"snapshot": token, "offset": len(rows)}
            if len(rows) < total
            else None
        )
        if "next" not in data or data["next"] != args:
            raise ValueError("Unexpected continuation")
        if args is None:
            return {
                "tool": tool,
                "snapshot": token,
                "records": rows,
                "citations": refs,
                **(
                    {"media_sources": media, "speaker_sources": speakers}
                    if tool == "bench_recall"
                    else {}
                ),
            }


async def reopen_record(session, tool, citation, *, scope="", as_of=""):
    """Recheck one indexed citation in a caller-selected trusted collection.

    Return fresh evidence and qualifications only on an exact match. Never
    use the cached record body or dispatch a tool selected by stored data.
    Transport errors propagate. Discard the hit on any failure.
    """
    from .citations import limitations, sources

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    def sha(value):
        return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value)

    if (
        not isinstance(citation, dict)
        or citation.keys() != {"tool", "arguments", "sha256"}
        or citation["tool"] != tool
        or not sha(citation["sha256"])
        or not isinstance(citation["arguments"], dict)
        or not isinstance(as_of, str)
        or (as_of and tool != "approved_recall")
    ):
        raise ValueError("Invalid collection citation")
    args = citation["arguments"]
    if tool == "bench_recall" and scope == "" and text(args.get("finding")):
        request = {"finding": args["finding"]}
    elif tool == "approved_recall" and text(scope) and text(args.get("topic")):
        request = {"scope": scope, "topic": args["topic"]}
        if as_of:
            request["as_of"] = as_of
    elif (
        tool == "drive_recall"
        and text(scope)
        and sha(args.get("sha256"))
        and type(args.get("turn")) is int
        and args["turn"] >= 0
    ):
        request = {"scope": scope, "sha256": args["sha256"], "turn": args["turn"]}
    else:
        raise ValueError("Unsupported collection locator")
    if request != args:
        raise ValueError("Unexpected arguments or different collection")
    expected = deepcopy(citation)
    result = await session.call_tool(tool, request)
    data = result.structuredContent
    if (
        result.isError
        or not isinstance(data, dict)
        or data.get("unavailable")
        or data.get("restart")
    ):
        return {"status": "unavailable"}
    refs = sources(tool, data)
    if refs != [expected]:
        return {"status": "changed" if refs else "unavailable"}
    return {"status": "matched", "evidence": data, "limits": limitations(tool, data)}
