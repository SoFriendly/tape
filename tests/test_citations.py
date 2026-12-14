import asyncio
import json
import sys
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import AsyncMock

from tape import Memory
from tape.citations import META, EvidenceTrail, limitations, sources


def reply(data):
    return SimpleNamespace(
        isError=False, structuredContent=data, meta={META: [{"tool": "report_check"}]}
    )


class Citations(TestCase):
    def test_transcript_window_rechecks_only_returned_pages(self):
        async def check():
            hit = {
                "scope": "demo",
                "agent": "claude",
                "session": "abc",
                "role": "user",
                "timestamp": 123,
                "turn_index": 1,
                "page_id": "a" * 64,
                "excerpt": "private content",
            }
            other = hit | {"page_id": "b" * 64, "turn_index": 2}
            client = SimpleNamespace(
                call_tool=AsyncMock(
                    side_effect=[
                        reply(
                            {
                                "before": None,
                                "anchor": hit,
                                "after": other,
                                "redaction": True,
                            }
                        ),
                        reply({"hits": [other], "redaction": True}),
                        reply(hit | {"text": "p", "redaction": True}),
                        reply({"unavailable": True}),
                    ]
                )
            )
            trail = EvidenceTrail(client)
            bounds = {"as_of": "2026-01-01"}
            for name in ("personal_seek", "personal_search"):
                await trail.call_tool(
                    name, {"scope": "demo", "query": "private query", **bounds}
                )
            self.assertEqual(len(trail.retrieved), 2)
            self.assertNotIn("private", str(trail.retrieved))
            self.assertEqual(
                [x["status"] for x in await trail.recheck()], ["matched", "unavailable"]
            )
            client.call_tool.assert_called_with(
                "page_read",
                {"scope": "demo", "page_id": "b" * 64, "max_chars": 1, **bounds},
            )
            self.assertEqual(
                sources("page_read", {"page_id": "p_1", "text": "not a transcript"}), []
            )

        asyncio.run(check())

    def test_limits_bound_to_matching_result_only(self):
        async def check():
            first = {
                "id": "x",
                "limits": "first sample only",
                "sdk_verdict": "Build unknown",
                "observation": "private",
            }
            second = first | {"limits": "different sample"}
            payload = {"findings": [first, second, first]}
            reviewed = limitations("bench_recall", payload)
            self.assertEqual(len(reviewed), 2)
            self.assertNotIn("private", str(reviewed))
            self.assertNotEqual(reviewed[0]["sha256"], reviewed[1]["sha256"])
            current = reply({"findings": [second]})
            client = SimpleNamespace(
                call_tool=AsyncMock(
                    side_effect=[
                        reply(payload),
                        current,
                        current,
                        reply({"unavailable": True}),
                        reply({"findings": []}),
                    ]
                )
            )
            trail = EvidenceTrail(client)
            await trail.call_tool("bench_recall", {"query": "private query"})
            self.assertNotIn("sample", str(trail.retrieved))
            changed, matched = await trail.recheck(include_limits=True)
            self.assertEqual(changed["status"], "changed")
            self.assertNotIn("limits", changed)
            self.assertEqual(matched, reviewed[1] | {"status": "matched"})
            for check in await trail.recheck(include_limits=True):
                self.assertEqual(check["status"], "unavailable")
                self.assertNotIn("limits", check)
            self.assertNotIn("sample", str(trail.retrieved))

        asyncio.run(check())

    def test_conflict_cutoff_and_team_limits_exclude_content(self):
        data = {
            "as_of": "2026-01-01",
            "candidates": [
                {
                    "scope": "game",
                    "topic": "bridge",
                    "conflict": True,
                    "alternatives": {"local": "private", "peer": "private"},
                }
            ],
        }
        (row,) = limitations("approved_recall", data)
        self.assertEqual(row["arguments"]["as_of"], "2026-01-01")
        self.assertEqual(len(row["limits"]), 2)
        self.assertNotIn("private", str(row))
        self.assertFalse(limitations("approved_recall", data | {"unavailable": True}))
        (team,) = limitations(
            "drive_recall",
            {
                "scope": "story",
                "evidence": {
                    "source": {"sha256": "d" * 64, "turn": 7},
                    "finding": "private",
                },
            },
        )
        self.assertNotIn("private", str(team))
        self.assertEqual(team["arguments"]["turn"], 7)
        self.assertFalse(limitations("unknown", data))

    def test_recheck_uses_cutoff_for_search_and_exact_lookup(self):
        async def check():
            args = {"scope": "travel", "topic": "window seat", "as_of": "2026-01-01"}
            hit = {
                "scope": "travel",
                "topic": "window seat",
                "record": {"statements": [{"quote": "aisle"}]},
            }
            search = reply({"candidates": [hit], "as_of": args["as_of"]})
            exact = reply(hit | {"as_of": args["as_of"]})
            client = SimpleNamespace(
                call_tool=AsyncMock(side_effect=[search, exact, exact])
            )
            trail = EvidenceTrail(client)
            await trail.call_tool(
                "approved_recall", {"scope": "travel", "query": "seat as of 2026-01-01"}
            )
            self.assertEqual((await trail.recheck())[0]["status"], "matched")
            client.call_tool.assert_called_with("approved_recall", args)
            await trail.call_tool("approved_recall", args)
            self.assertEqual(len(trail.retrieved), 1)

        asyncio.run(check())

    def test_approved_query_reopens_current_record_and_detects_change(self):
        async def check():
            hit = {
                "scope": "travel",
                "topic": "window seat",
                "record": {"statements": [{"quote": "secret"}]},
            }
            result = reply({"candidates": [hit, hit]})
            client = SimpleNamespace(call_tool=AsyncMock(return_value=result))
            trail = EvidenceTrail(client)
            await trail.call_tool(
                "approved_recall", {"scope": "travel", "query": "private search"}
            )
            self.assertEqual(len(trail.retrieved), 1)
            self.assertNotIn("secret", str(trail.retrieved))
            self.assertNotIn("private search", str(trail.retrieved))
            trail.retrieved[0]["tool"] = "report_check"
            for row, status in [
                (hit, "matched"),
                (
                    hit
                    | {
                        "conflict": True,
                        "record": None,
                        "alternatives": {"local": hit["record"], "peer": {}},
                    },
                    "changed",
                ),
                (hit | {"record": None}, "unavailable"),
                ({"unavailable": True}, "unavailable"),
            ]:
                client.call_tool.return_value = reply(row)
                self.assertEqual((await trail.recheck())[0]["status"], status)
                client.call_tool.assert_called_with(
                    "approved_recall", {"scope": "travel", "topic": "window seat"}
                )
            with self.assertRaises(ValueError):
                await trail.call_tool("report_check", {})

        asyncio.run(check())

    def test_drive_and_camera(self):
        row = {
            "scope": "reader",
            "evidence": {
                "source": {"turn": 0, "sha256": "d" * 64},
                "finding": {"value": "hidden"},
            },
        }
        refs = sources("drive_recall", row)
        self.assertNotIn("hidden", str(refs))
        self.assertEqual(
            refs[0]["arguments"], {"scope": "reader", "turn": 0, "sha256": "d" * 64}
        )
        self.assertFalse(sources("drive_recall", {"scope": "reader", "catalog": {}}))
        self.assertFalse(
            sources(
                "bench_recall",
                {
                    "source": "clip",
                    "evidence": {"file": "test"},
                    "camera": {"status": "unverified"},
                },
            )
        )
        self.assertFalse(sources("bench_recall", {"catalog": [{"id": "abc"}]}))

    @skipUnless(find_spec("mcp"), "mcp extra required")
    def test_timeline_stdio(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def check(path):
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "tape.mcp_server", "--archive", str(path)],
            )
            async with stdio_client(params) as streams, ClientSession(*streams) as c:
                await c.initialize()
                trail = EvidenceTrail(c)
                queries = {
                    k: {"field": "gate", "action": "enter", "side": k}
                    for k in ("before", "after")
                }
                bare = await trail.call_tool(
                    "handoff", {"queries": queries, "values_only": True}
                )
                self.assertEqual(
                    bare.structuredContent, {"before": "open", "after": "locked"}
                )
                self.assertFalse(bare.meta)
                self.assertFalse(trail.retrieved)
                result = await trail.call_tool("handoff", {"queries": queries})
                self.assertEqual(
                    json.loads(result.content[0].text), result.structuredContent
                )
                self.assertEqual(result.meta[META], trail.retrieved)
                self.assertNotIn("locked", str(result.meta))
                self.assertEqual(
                    [r["arguments"]["number"] for r in trail.retrieved], [0, 1]
                )
                await trail.call_tool("recall", queries["before"])
                self.assertEqual(
                    [r["status"] for r in await trail.recheck()], ["matched", "matched"]
                )

        with TemporaryDirectory() as root:
            path = Path(root) / "story.cart"
            with Memory(path) as m:
                m.record("start", {"gate": "open"})
                m.record("enter", {"gate": "locked"})
            asyncio.run(check(path))
