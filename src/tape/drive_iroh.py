"""Optional QUIC transport. Only explicit Iroh streams use public discovery."""

import asyncio
import json
import threading
from contextlib import contextmanager

import iroh

from .drive_links import claim
from .drive_stream import VERSION, _check, _sign, encode, hex_id, require
from .drive_transport import LIMIT

ALPN = VERSION.encode()


async def bind(node=None, *, local=False):
    builder = iroh.EndpointBuilder()
    if local:
        builder.apply_minimal()
        builder.bind_addr("127.0.0.1:0")
        builder.bind_addr("[::1]:0")
    else:
        builder.apply_n0()
    if node:
        builder.secret_key(node.key.private_bytes_raw())
        builder.alpns([ALPN])
    endpoint = await builder.bind()
    if node:
        require(endpoint.id().to_bytes().hex() == node.device)
    return endpoint


def dispatch(node, transport_id, envelope):
    # Ephemeral dialing endpoints never need to publish the subscriber's
    # persistent identity. A signed request binds the channel and publisher.
    device = hex_id(envelope["device"])
    body = envelope["body"]
    _check(device, "iroh", [node.device, transport_id, body], envelope["signature"])
    if "join" in body:
        return claim(node, device, body["join"], body["contact"])
    with node.db() as db:
        require(node.profile(db, body["stream"])["endpoint"] == "iroh")
    return node.exchange(device, body)


async def respond(node, incoming):
    conn = None
    try:
        async with asyncio.timeout(12):
            conn = await (await incoming.accept()).connect()
            require(conn.alpn() == ALPN)
            stream = await conn.accept_bi()
            raw = await stream.recv().read_to_end(LIMIT)
            result = await asyncio.to_thread(
                dispatch, node, conn.remote_id().to_bytes().hex(), json.loads(raw)
            )
            data = encode(result)
            require(len(data) <= LIMIT)
            await stream.send().write_all(data)
            await stream.send().finish()
            await stream.send().stopped()
    except Exception:  # noqa: BLE001 - do not expose grant state or input
        if conn:
            conn.close(1, b"refused")
    finally:
        if conn:
            conn.close(0, b"")


async def serve(node, endpoint):
    tasks = set()
    try:
        while incoming := await endpoint.accept_next():
            if len(tasks) >= 12:
                await incoming.refuse()
                continue
            task = asyncio.create_task(respond(node, incoming))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _connect(endpoint, addr):
    # A newly online publisher can be absent from discovery briefly. Retry
    # only the dial, inside the caller's total timeout, before sending bytes.
    for attempt in range(4):
        try:
            return await endpoint.connect(addr, ALPN)
        except iroh.IrohError as exc:
            if attempt == 3 or exc.kind() not in (
                iroh.IrohErrorKind.CONNECT,
                iroh.IrohErrorKind.TIMEOUT,
                iroh.IrohErrorKind.RELAY,
            ):
                raise
            await asyncio.sleep(2**attempt)


async def call(node, endpoint, publisher, body, *, addresses=()):
    async with asyncio.timeout(15):
        addr = iroh.EndpointAddr(
            iroh.EndpointId.from_bytes(bytes.fromhex(hex_id(publisher))),
            None,
            list(addresses),
        )
        conn = await _connect(endpoint, addr)
        try:
            require(
                conn.remote_id().to_bytes().hex() == publisher and conn.alpn() == ALPN
            )
            channel = endpoint.id().to_bytes().hex()
            request = encode(
                {
                    "device": node.device,
                    "body": body,
                    "signature": _sign(node.key, "iroh", [publisher, channel, body]),
                }
            )
            require(len(request) <= LIMIT)
            stream = await conn.open_bi()
            await stream.send().write_all(request)
            await stream.send().finish()
            return json.loads(await stream.recv().read_to_end(LIMIT))
        finally:
            conn.close(0, b"")


async def request_access(node, publisher, token):
    endpoint = await bind()
    try:
        reply = await call(
            node, endpoint, publisher, {"join": token, "contact": node.contact}
        )
        if reply.get("pending") is True:
            return {"pending": True}
        invite = reply["invite"]
        info = node.inspect(invite)
        require(info["publisher"] == publisher and info["endpoint"] == "iroh")
        return {"invite": invite}
    finally:
        await endpoint.close()


@contextmanager
def network(node, hosting):
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    def run(coro):
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout=20)
        finally:
            future.cancel()

    endpoint = None
    listener = None
    try:
        endpoint = run(bind(node if hosting else None))
        if hosting:
            listener = asyncio.run_coroutine_threadsafe(serve(node, endpoint), loop)

        def sync(stream, host):
            if listener and listener.done():
                raise RuntimeError("Listener stopped")
            for _ in range(4):
                result = run(call(node, endpoint, host, node.request(stream)))
                if not node.accept(stream, result):
                    break

        yield sync
    finally:
        try:
            if endpoint:
                run(endpoint.close())
            if listener:
                listener.result(timeout=3)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join()
            loop.close()
