from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from tape.record_pages import SnapshotChanged, read_collection


def client(*data):
    return SimpleNamespace(
        call_tool=AsyncMock(
            side_effect=[
                SimpleNamespace(isError=False, structuredContent=row) for row in data
            ]
        )
    )


class ReadCollection(IsolatedAsyncioTestCase):
    def setUp(self):
        self.args = {"records": True, "offset": 1, "snapshot": "one"}
        self.start = {
            "snapshot": "one",
            "total": 2,
            "findings": [{"id": "a"}],
            "next": self.args,
            "media_sources": {"a": {"video": ["clip"]}},
        }
        self.end = self.start | {
            "findings": [{"id": "b"}],
            "next": None,
            "media_sources": {},
        }

    async def test_read_in_order(self):
        session = client(self.start, self.end)
        result = await read_collection(session, "bench_recall")
        self.assertEqual(result["records"], [{"id": "a"}, {"id": "b"}])
        self.assertEqual(
            [ref["arguments"] for ref in result["citations"]],
            [{"finding": "a"}, {"finding": "b"}],
        )
        self.assertEqual(result["media_sources"], self.start["media_sources"])
        session.call_tool.assert_awaited_with("bench_recall", self.args)

    async def test_no_partial_results(self):
        for last in (
            {"restart": True},
            self.end | {"snapshot": "two"},
            self.end | {"total": 4},
        ):
            with self.assertRaises(SnapshotChanged):
                await read_collection(client(self.start, last), "bench_recall")
        with self.assertRaises(RuntimeError):
            await read_collection(
                client(self.start, {"unavailable": True}), "bench_recall"
            )
        with self.assertRaises(ValueError):
            await read_collection(
                client(self.start, self.end | {"findings": [{"id": "a"}]}),
                "bench_recall",
            )

    async def test_reject_external_redirects_and_limits(self):
        for change in (
            {"scope": "other"},
            {"offset": 0},
            {"query": "new"},
            {"source": "clip"},
        ):
            session = client(self.start | {"next": self.args | change})
            with self.assertRaises(ValueError):
                await read_collection(session, "bench_recall")
            session.call_tool.assert_awaited_once()
        with self.assertRaises(ValueError):
            await read_collection(client(self.start), "bench_recall", max_records=1)
        for tool in ("approved_recall", "drive_recall", "other"):
            with self.assertRaises(ValueError):
                await read_collection(client(), tool)

    async def test_approved_date_and_conflict(self):
        scope = {"scope": "demo", "as_of": "2026-01-01"}
        hit = {
            "topic": "left gate",
            "scope": "demo",
            "conflict": True,
            "alternatives": {"local": {}, "peer": {}},
        }
        data = scope | {"records": [hit], "snapshot": "one", "total": 1, "next": None}
        result = await read_collection(client(data), "approved_recall", **scope)
        self.assertEqual(
            result["citations"][0]["arguments"], scope | {"topic": "left gate"}
        )
        with self.assertRaises(ValueError):
            await read_collection(
                client(data | {"records": [hit | {"scope": "other"}]}),
                "approved_recall",
                **scope,
            )

    async def test_empty_and_signed(self):
        data = {
            "scope": "team",
            "snapshot": "one",
            "total": 0,
            "next": None,
            "records": [],
        }
        result = await read_collection(client(data), "drive_recall", scope="team")
        self.assertEqual(result["records"], [])
        data.update(
            total=1,
            records=[
                {"source": {"sha256": "x", "turn": 0}, "finding": {"value": "yes"}}
            ],
        )
        result = await read_collection(client(data), "drive_recall", scope="team")
        self.assertEqual(
            result["citations"][0]["arguments"],
            {"scope": "team", "sha256": "x", "turn": 0},
        )

    async def test_refresh_reorders_drops_and_rechecks_attachments(self):
        from tape.record_pages import fingerprint

        result = await read_collection(client(self.start, self.end), "bench_recall")
        a, b = result["records"]
        probe = {
            "snapshot": "new",
            "total": 2,
            "fingerprints": [fingerprint(r, result) for r in (b, a)],
        }
        session = client(probe)
        result["citations"].clear()
        fresh = await read_collection(session, "bench_recall", previous=result)
        session.call_tool.assert_awaited_once_with(
            "bench_recall", {"records": True, "fingerprints": True}
        )
        self.assertEqual(fresh["records"], [b, a])
        self.assertEqual(len(fresh["citations"]), 2)
        self.assertEqual(fresh["media_sources"], result["media_sources"])
        result["media_sources"]["a"]["video"].append("fake")
        self.assertNotIn("fake", str(fresh))
        full = {
            "snapshot": "new",
            "total": 2,
            "next": None,
            "findings": [b, a],
            "media_sources": {"a": {"video": ["clip"]}},
        }
        # A tampered prior attachment cannot be reused.
        session = client(probe, full)
        self.assertEqual(
            await read_collection(session, "bench_recall", previous=result), fresh
        )
        session.call_tool.assert_awaited_with(
            "bench_recall", {"records": True, "snapshot": "new", "offset": 0}
        )
        stale = client(probe, {"restart": True})
        with self.assertRaises(SnapshotChanged):
            await read_collection(stale, "bench_recall", previous=result)
        empty = await read_collection(
            client({"snapshot": "zero", "total": 0, "fingerprints": []}),
            "bench_recall",
            previous=fresh,
        )
        for key in ("records", "citations", "media_sources", "speaker_sources"):
            self.assertFalse(empty[key])

    async def test_refresh_changed_page_only(self):
        from tape.record_pages import fingerprint

        rows = [
            {"topic": str(i), "scope": "story", "record": {"v": i}} for i in range(9)
        ]
        previous = {"tool": "approved_recall", "records": rows}
        modified = rows.copy()
        modified[5] = modified[5] | {"record": {"v": 56}}
        args = {"records": True, "scope": "story", "snapshot": "new"}
        start = {"total": 9, "scope": "story", "snapshot": "new"}
        probe = start | {"fingerprints": [fingerprint(r) for r in modified]}
        middle = start | {"records": modified[4:8], "next": args | {"offset": 8}}
        session = client(probe, middle)
        result = await read_collection(
            session, "approved_recall", scope="story", previous=previous
        )
        self.assertEqual(session.call_tool.await_count, 2)
        session.call_tool.assert_awaited_with("approved_recall", args | {"offset": 4})
        self.assertEqual(result["records"], modified)
        with self.assertRaises(SnapshotChanged):
            await read_collection(
                client(probe, middle | {"records": rows[4:8]}),
                "approved_recall",
                scope="story",
                previous=previous,
            )
        for bad in (
            {"scope": "elsewhere"},
            {"total": 11},
            {"fingerprints": ["g" * 64] * 9},
        ):
            with self.assertRaises(ValueError):
                await read_collection(
                    client(probe | bad),
                    "approved_recall",
                    scope="story",
                    previous=previous,
                )
