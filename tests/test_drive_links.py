import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from tape import drive_links as links
from tape.drive_stream import Node


class Links(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

        def device(name):
            folder = root / name
            (folder / "work").mkdir(parents=True)
            (folder / "projects.json").write_text(
                json.dumps({"work": str(folder / "work")})
            )
            return Node(folder)

        self.host = device("host")
        self.peer = device("peer")
        self.other = device("other")
        self.sid = self.host.create(
            "work", "test", "curated", endpoint="iroh", consent=True
        )
        self.code = links.issue(self.host, self.sid)
        self.publisher, self.token = links.parse(
            "https://example.org/join#" + self.code
        )
        self.key = links.digest(self.token)

    def claim(self, peer):
        return links.claim(self.host, peer.device, self.token, peer.contact)

    def test_pending(self):
        self.assertEqual(self.claim(self.peer), {"pending": True})
        with self.assertRaises(ValueError):
            self.claim(self.other)
        with self.assertRaises(ValueError):
            links.decide(self.host, self.sid, self.key, self.other.device, True)
        with self.host.db() as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM members").fetchone()[0], 0
            )
        links.decide(self.host, self.sid, self.key, self.peer.device, False)
        with self.assertRaises(ValueError):
            self.claim(self.peer)

    def test_expiration(self):
        self.claim(self.peer)
        with self.host.db(True) as db:
            db.execute("UPDATE joins SET expires=0")
        with self.assertRaises(ValueError):
            links.decide(self.host, self.sid, self.key, self.peer.device, True)
        with self.assertRaises(ValueError):
            self.claim(self.peer)

    async def test_quic(self):
        try:
            from tape import drive_iroh as net
        except ModuleNotFoundError as exc:
            if exc.name == "iroh":
                self.skipTest("install the iroh extra")
            raise
        server = await net.bind(self.host, local=True)
        self.addAsyncCleanup(server.close)
        client = await net.bind(local=True)
        self.addAsyncCleanup(client.close)
        task = asyncio.create_task(net.serve(self.host, server))

        async def cleanup():
            await server.close()
            await asyncio.wait_for(task, 3)

        self.addAsyncCleanup(cleanup)

        async def call(body):
            return await net.call(
                self.peer,
                client,
                self.publisher,
                body,
                addresses=server.bound_sockets(),
            )

        join = {"join": self.token, "contact": self.peer.contact}
        self.assertEqual(await call(join), {"pending": True})
        links.decide(self.host, self.sid, self.key, self.peer.device, True)
        invite = (await call(join))["invite"]
        self.peer.subscribe(
            "work", invite, "iroh", publisher=self.publisher, consent=True
        )
        self.host.publish(
            self.sid,
            kind="finding",
            source="one",
            agent="owner",
            observed=1234,
            text="evidence",
        )
        self.peer.accept(self.sid, await call(self.peer.request(self.sid)))
        self.assertEqual(len(self.peer.activity(self.sid)), 1)
        self.host.revoke(self.sid, self.peer.device)
        with self.assertRaises(net.iroh.IrohError):
            await call(self.peer.request(self.sid))
        with self.assertRaises(ValueError):
            self.claim(self.peer)

        _, token = links.parse(links.issue(self.host, self.sid))
        renewed = {"join": token, "contact": self.peer.contact}
        self.assertEqual(await call(renewed), {"pending": True})
        links.decide(self.host, self.sid, links.digest(token), self.peer.device, True)
        with self.assertRaises(net.iroh.IrohError):
            await call(self.peer.request(self.sid))
        self.peer.leave(self.sid)
        fresh = (await call(renewed))["invite"]
        self.assertIn("generation", fresh)
        self.peer.subscribe(
            "work", fresh, "iroh", publisher=self.publisher, consent=True
        )
        self.peer.accept(self.sid, await call(self.peer.request(self.sid)))
        self.assertEqual(len(self.peer.activity(self.sid)), 1)

    def test_public_discovery_needs_separate_consent(self):
        from unittest.mock import patch

        from tape.drive_service import Service

        with (
            patch("tape.drive_service.deck_history.owner", return_value=True),
            patch("tape.drive_service.Service.run"),
        ):
            service = Service(self.host.home)
            self.addCleanup(service.close)
            with self.assertRaises(ValueError):
                service.handle(
                    {
                        "action": "create",
                        "scope": "work",
                        "endpoint": "iroh",
                        "consent": True,
                        "mode": "curated",
                        "label": "demo",
                    }
                )
            with self.assertRaises(ValueError):
                service.handle(
                    {
                        "action": "claim",
                        "publisher": self.publisher,
                        "consent": True,
                        "code": self.code,
                    }
                )

    def test_reject_transport_substitution(self):
        invite = self.host.invite(self.sid, self.peer.contact, consent=True)
        with self.assertRaises(ValueError):
            self.peer.subscribe(
                "work", invite, "127.0.0.1:9443", publisher=self.publisher, consent=True
            )

    def test_cancel_unused(self):
        links.decide(self.host, self.sid, self.key, None, False)
        with self.assertRaises(ValueError):
            self.claim(self.peer)

    async def test_dial_retry_limits(self):
        from unittest.mock import AsyncMock, patch

        try:
            from tape import drive_iroh as net
        except ModuleNotFoundError as exc:
            if exc.name == "iroh":
                self.skipTest("install the iroh extra")
            raise

        class DialError(Exception):
            def __init__(self, kind):
                super().__init__()
                self.category = kind

            def kind(self):
                return self.category

        transient = DialError(net.iroh.IrohErrorKind.CONNECT)
        permanent = DialError(net.iroh.IrohErrorKind.ALPN)
        endpoint = AsyncMock()
        with (
            patch.object(net.iroh, "IrohError", DialError),
            patch.object(net.asyncio, "sleep", new_callable=AsyncMock) as wait,
        ):
            endpoint.connect.side_effect = [transient, "connected"]
            self.assertEqual(await net._connect(endpoint, "addr"), "connected")
            wait.assert_awaited_once_with(1)
            endpoint.connect.reset_mock()
            endpoint.connect.side_effect = transient
            with self.assertRaises(DialError):
                await net._connect(endpoint, "addr")
            self.assertEqual(endpoint.connect.await_count, 4)
            endpoint.connect.reset_mock()
            endpoint.connect.side_effect = permanent
            with self.assertRaises(DialError):
                await net._connect(endpoint, "addr")
            self.assertEqual(endpoint.connect.await_count, 1)
