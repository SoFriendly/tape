import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from tape.collection_watch import watch_collection
from tape.record_pages import SnapshotChanged, fingerprint


def personal(snapshot, quote):
    records = (
        []
        if not quote
        else [{"topic": "delivery day", "scope": "book", "record": {"quote": quote}}]
    )
    return {
        "tool": "approved_recall",
        "snapshot": snapshot,
        "records": records,
        "citations": [
            {
                "tool": "approved_recall",
                "arguments": {"scope": "book", "topic": "delivery day"},
            }
            for _ in records
        ],
    }


def reply(data):
    return SimpleNamespace(isError=False, structuredContent=data)


class CollectionWatch(IsolatedAsyncioTestCase):
    async def test_quiet_refresh_replacement_and_withdrawal(self):
        record = {"id": "measurement", "observation": "initial"}
        revised = record | {"observation": "updated"}

        def full(token, row):
            return reply(
                {
                    "total": 1,
                    "findings": [row],
                    "next": None,
                    "snapshot": token,
                    "media_sources": {"measurement": {"frames": ["camera"]}},
                }
            )

        def probe(token, row):
            hashes = (
                [fingerprint(row, full(token, row).structuredContent)] if row else []
            )
            return reply(
                {"total": len(hashes), "snapshot": token, "fingerprints": hashes}
            )

        session = SimpleNamespace(
            call_tool=AsyncMock(
                side_effect=[
                    full("a", record),
                    probe("a", record),
                    probe("b", revised),
                    full("b", revised),
                    probe("c", None),
                ]
            )
        )
        stream = watch_collection(session, "bench_recall", interval=0.001)
        initial = await anext(stream)
        self.assertEqual(initial["type"], "snapshot")
        (key,) = initial["order"]
        self.assertEqual(
            initial["upserts"][key]["media_sources"], {"frames": ["camera"]}
        )
        initial["upserts"][key]["record"]["observation"] = "local edit"
        update = await anext(stream)
        self.assertEqual(session.call_tool.await_count, 4)
        self.assertEqual(update["base"], "a")
        self.assertEqual(update["type"], "delta")
        self.assertEqual(update["order"], [key])
        self.assertEqual(update["upserts"][key]["record"], revised)
        self.assertNotEqual(
            update["upserts"][key]["citation"], initial["upserts"][key]["citation"]
        )
        gone = await anext(stream)
        self.assertEqual(
            gone,
            {
                "type": "delta",
                "base": "b",
                "snapshot": "c",
                "order": [],
                "upserts": {},
                "removed": [key],
            },
        )
        self.assertNotIn("measurement", str(gone))
        await stream.aclose()
        self.assertEqual(session.call_tool.await_count, 5)

    async def test_cutoff_and_reset_after_race(self):
        first = personal("one", "Tuesday")
        with patch(
            "tape.collection_watch.read_collection",
            side_effect=[
                first,
                SnapshotChanged(),
                personal("two", "Monday"),
                RuntimeError("unavailable"),
            ],
        ) as read:
            stream = watch_collection(
                None,
                "approved_recall",
                scope="book",
                as_of="2026-01-01",
                interval=0.001,
            )
            self.assertEqual((await anext(stream))["type"], "snapshot")
            self.assertEqual(await anext(stream), {"type": "invalidate"})
            event = await anext(stream)
            self.assertEqual(event["type"], "snapshot")
            self.assertIsNone(event["base"])
            self.assertNotIn("Tuesday", str(event))
            self.assertIsNone(read.await_args.kwargs["previous"])
            self.assertEqual(read.await_args.kwargs["as_of"], "2026-01-01")
            with self.assertRaises(RuntimeError):
                await anext(stream)
            with self.assertRaises(StopAsyncIteration):
                await anext(stream)

    async def test_timeouts_and_cancellation(self):
        for value in (0, -1, True, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                await anext(watch_collection(None, "bench_recall", interval=value))
        entered = asyncio.Event()

        async def blocked(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        with patch("tape.collection_watch.read_collection", side_effect=blocked):
            with self.assertRaises(TimeoutError):
                await anext(watch_collection(None, "bench_recall", timeout=0.01))
            entered.clear()
            stream = watch_collection(None, "bench_recall")
            task = asyncio.create_task(anext(stream))
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            with self.assertRaises(StopAsyncIteration):
                await anext(stream)
