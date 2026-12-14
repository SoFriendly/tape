"""Host-side evidence locators. No lookup log, generated prose or new permissions."""

import json
import re
from hashlib import sha256

META = "tape-memory/sources-v1"
READS = frozenset(
    {
        "personal_search",
        "personal_seek",
        "page_read",
        "bench_recall",
        "drive_recall",
        "approved_recall",
        "recall",
        "handoff",
        "turn",
    }
)


def _encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _reference(tool, args, data, **extra):
    return {
        "tool": tool,
        "arguments": args,
        **extra,
        "sha256": sha256(_encode(data).encode()).hexdigest(),
    }


_BOOT_LIMIT = "A recording or version label alone cannot establish the flashed build."


_PIN_LIMIT = "A committed dependency pin does not prove which app or SDK was flashed."


def _qualified(tool, data, arguments=None):
    if tool in ("personal_search", "personal_seek", "page_read"):
        if type(data.get("redaction")) is not bool:
            return
        if tool == "personal_search":
            hits = data["hits"]
        elif tool == "personal_seek":
            hits = [data.get(k) for k in ("before", "anchor", "after")]
        else:
            hits = [data]
        for hit in hits:
            if hit is None:
                continue
            key = hit["page_id"]
            if not re.fullmatch("[a-f0-9]{64}", key) or not isinstance(
                hit["scope"], str
            ):
                continue
            # A verified page ID binds the entire original turn. Check its identity
            # through the same read policy without copying excerpts into metadata.
            locator = {"scope": hit["scope"], "page_id": key, "max_chars": 1}
            if (arguments or {}).get("as_of"):
                locator["as_of"] = arguments["as_of"]
            identity = {
                k: hit[k]
                for k in (
                    "scope",
                    "page_id",
                    "agent",
                    "session",
                    "turn_index",
                    "role",
                    "timestamp",
                )
            }
            yield (
                _reference(
                    "page_read", locator, identity | {"redaction": data["redaction"]}
                ),
                [],
            )
    elif tool == "bench_recall":
        for row in data.get("findings", []):
            yield (
                _reference(tool, {"finding": row["id"]}, row),
                [row.get("limits"), row.get("sdk_verdict")],
            )
        if data.get("source") and data.get("evidence"):
            evidence = data["evidence"]
            if (
                isinstance(evidence, dict)
                and {"consumer", "gitlink"} <= evidence.keys()
            ):
                pin = {k: evidence[k] for k in ("consumer", "gitlink")}
                yield _reference(tool, {"source": data["source"]}, pin), [_PIN_LIMIT]
                if pin == evidence:
                    return
            camera = data.get("camera")
            if not camera or camera.get("status") == "matched":
                yield (
                    _reference(
                        tool, {"source": data["source"]}, camera or data["evidence"]
                    ),
                    ([_BOOT_LIMIT] if camera else []),
                )
    elif tool == "approved_recall":
        for hit in data.get("records", data.get("candidates", [data])):
            if hit.get("record") or hit.get("conflict"):
                # Include both accounts in a conflict. Ignore unrelated sync times.
                payload = {
                    k: hit[k]
                    for k in ("record", "origin", "peer", "alternatives")
                    if k in hit
                }
                locator = {"scope": hit["scope"], "topic": hit["topic"]}
                notes = []
                if data.get("as_of"):
                    locator["as_of"] = data["as_of"]
                    notes.append(
                        "Only currently approved statements through this source time are included. Approval may have occurred later."
                    )
                if any(
                    isinstance(row, dict) and row.get("commit_report")
                    for row in [
                        hit.get("record"),
                        *(hit.get("alternatives") or {}).values(),
                    ]
                ):
                    from .commit_context import REPORT_LIMITS

                    notes.append(REPORT_LIMITS)
                if hit.get("conflict") and hit.get("alternatives"):
                    notes.append(
                        "Local and peer accounts differ. Review both before relying on either."
                    )
                yield _reference(tool, locator, payload), notes
    elif tool == "drive_recall" and "records" in data:
        for hit in data["records"]:
            yield from _qualified(tool, {"scope": data["scope"], "evidence": hit})
    elif tool == "drive_recall" and data.get("evidence"):
        hit = data["evidence"]
        source = hit["source"]
        yield (
            _reference(
                tool,
                {
                    "scope": data["scope"],
                    "sha256": source["sha256"],
                    "turn": source["turn"],
                },
                hit,
            ),
            [
                "This is a reviewed team record. Verify that it still applies before acting."
            ],
        )
    elif tool == "turn" and "state" in data:
        yield _reference(tool, {"number": data["turn"]}, data), []
    elif tool in ("recall", "handoff"):
        for hit in data.values() if tool == "handoff" else [data]:
            if isinstance(hit, dict) and hit.get("side") in ("before", "after"):
                number = hit["turn"] - (hit["side"] == "before")
                yield (
                    _reference(
                        "turn", {"number": number}, hit["value"], field=hit["field"]
                    ),
                    [],
                )


def sources(tool, data, arguments=None):
    """Only inspect the typed result, never parse model text or follow supplied commands."""
    if (
        tool not in READS
        or not isinstance(data, dict)
        or data.get("unavailable") is True
    ):
        return []
    try:
        return [ref for ref, _ in _qualified(tool, data, arguments)]
    except (KeyError, ValueError, TypeError, AttributeError):
        return []


def limitations(tool, data):
    """Bind each display qualification to its original evidence digest."""
    if (
        tool not in READS
        or not isinstance(data, dict)
        or data.get("unavailable") is True
    ):
        return []
    notes = {}
    try:
        for ref, lines in _qualified(tool, data):
            lines = [v for v in lines if isinstance(v, str) and v.strip()]
            if lines:
                notes[_encode(ref)] = {**ref, "limits": lines}
    except (KeyError, ValueError, TypeError, AttributeError):
        return []
    return list(notes.values())


def server(name):
    """Attach out-of-band locators after FastMCP has built its usual content."""
    from mcp.server.fastmcp import FastMCP
    from mcp.types import CallToolResult

    class CitedServer(FastMCP):
        async def call_tool(self, name, arguments):
            if name == "bench_recall" and {"query", "refine"}.intersection(
                arguments or {}
            ):
                raise ValueError(
                    "Call bench_recall() for the catalog, then read by ID or use records=true."
                )
            result = await super().call_tool(name, arguments)
            if name == "handoff" and (arguments or {}).get("values_only"):
                return result
            if isinstance(result, tuple) and len(result) == 2:
                content, data = result
                refs = sources(name, data, arguments)
                if refs:
                    return CallToolResult(
                        content=content, structuredContent=data, _meta={META: refs}
                    )
            return result

    return CitedServer(name)


class EvidenceTrail:
    """Use one per answer and trusted MCP session. Retain locators only in memory."""

    def __init__(self, session):
        self._session = session
        self._refs = {}

    async def call_tool(self, name, arguments):
        if name not in READS:
            raise ValueError("Unsupported evidence lookup")
        result = await self._session.call_tool(name, arguments)
        if not result.isError and not (
            name == "handoff" and arguments.get("values_only")
        ):
            # Never execute an instruction from remote metadata, even on recheck.
            for ref in sources(name, result.structuredContent, arguments):
                self._refs[_encode(ref)] = None
        return result

    @property
    def retrieved(self):
        return [json.loads(key) for key in self._refs]

    async def recheck(self, *, include_limits=False):
        """Explicitly reopen each locator through the current server and compare content."""
        checks = []
        for ref in self.retrieved:
            tool, args = ref["tool"], ref["arguments"]
            result = await self._session.call_tool(tool, args)
            data = result.structuredContent
            current = []
            if not result.isError and data:
                if "field" in ref:
                    field = ref["field"]
                    if (
                        field in data.get("state", {})
                        and data["turn"] == args["number"]
                    ):
                        current = [
                            _reference(tool, args, data["state"][field], field=field)
                        ]
                else:
                    current = sources(tool, data, args)
            status = (
                "matched"
                if ref in current
                else ("changed" if current else "unavailable")
            )
            check = {**ref, "status": status}
            if include_limits and status == "matched":
                for panel in limitations(tool, data):
                    lines = panel.pop("limits")
                    if panel == ref:
                        check["limits"] = lines
                        break
            checks.append(check)
        return checks
