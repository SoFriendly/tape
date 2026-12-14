from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from tape.citations import sources
from tape.record_pages import reopen_record


def session(data, error=False):
    reply = SimpleNamespace(isError=error, structuredContent=data)
    return SimpleNamespace(call_tool=AsyncMock(return_value=reply))


class ReopenRecord(IsolatedAsyncioTestCase):
    async def test_fresh_limits_and_attachments(self):
        tool = "bench_recall"
        data = {"findings": [{"id": "a", "limits": "one device"}]}
        (ref,) = sources(tool, data)
        live = data | {"media_sources": {"a": {"photo": ["current"]}}}
        client = session(live)
        check = await reopen_record(client, tool, ref)
        self.assertEqual(check["status"], "matched")
        self.assertEqual(check["limits"], [ref | {"limits": ["one device"]}])
        self.assertEqual(check["evidence"], live)
        client.call_tool.assert_awaited_once_with(tool, {"finding": "a"})

    async def test_stale_private_data_stays_out(self):
        tool = "approved_recall"
        boundary = {"scope": "one", "as_of": "2026-01-01"}
        data = boundary | {"topic": "trip", "record": {"quote": "trains"}}
        (ref,) = sources(tool, data)
        self.assertEqual(
            (await reopen_record(session(data), tool, ref, **boundary))["status"],
            "matched",
        )
        updated = data | {"record": {"quote": "buses"}}
        self.assertEqual(
            await reopen_record(session(updated), tool, ref, **boundary),
            {"status": "changed"},
        )
        for client in (
            session(data, True),
            session(None),
            session(data | {"restart": True}),
            session({"unavailable": True}),
        ):
            self.assertEqual(
                await reopen_record(client, tool, ref, **boundary),
                {"status": "unavailable"},
            )
        client = session(None)
        for options in (
            {},
            {"scope": "one"},
            boundary | {"scope": "two"},
            boundary | {"as_of": "later"},
        ):
            with self.assertRaises(ValueError):
                await reopen_record(client, tool, ref, **options)
        client.call_tool.assert_not_awaited()

    async def test_exact_reads_only(self):
        tool = "drive_recall"
        data = {"scope": "one", "evidence": {"source": {"sha256": "a" * 64, "turn": 0}}}
        (ref,) = sources(tool, data)
        client = session(data)
        for extra in (
            {"turn": False},
            {"turn": -1},
            {"sha256": "bad"},
            {"question": "other"},
            {"records": True},
        ):
            with self.assertRaises(ValueError):
                await reopen_record(
                    client,
                    tool,
                    ref | {"arguments": ref["arguments"] | extra},
                    scope="one",
                )
        for name in ("report_check", "bench_recall", "approved_recall"):
            with self.assertRaises(ValueError):
                await reopen_record(client, name, ref | {"tool": name}, scope="one")
        client.call_tool.assert_not_awaited()
        self.assertEqual(
            (await reopen_record(client, tool, ref, scope="one"))["status"], "matched"
        )
