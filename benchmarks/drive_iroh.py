"""Two-device Iroh check. Use --public-discovery only with consent on both devices."""

import argparse
import asyncio
import json
import os
import shlex
import sys
import tempfile
import time
from pathlib import Path

import iroh

from tape import drive_iroh as net
from tape import drive_links as links
from tape.drive_stream import Node
from tape.drive_transport import address
from tape.personal import _identity


def participant(root):
    home = Path(root).resolve()
    (home / "work").mkdir()
    (home / "projects.json").write_text(json.dumps({"demo": str(home / "work")}))
    return Node(home)


async def publisher(public=False):
    with tempfile.TemporaryDirectory() as tmp:
        node = participant(tmp)
        sid = node.create("demo", "replay", "curated", endpoint="iroh", consent=True)
        node.publish(
            sid,
            kind="finding",
            text="controlled finding",
            agent="owner",
            source="one",
            observed=time.time(),
        )
        code = links.issue(node, sid)
        token = links.parse(code)[1]
        if public:
            server = await net.bind(node)
        else:
            ip = os.environ["SSH_CONNECTION"].split()[2]
            address(ip + ":9443")
            builder = iroh.EndpointBuilder()
            builder.apply_minimal()
            builder.bind_addr(ip + ":0")
            builder.bind_addr("[::1]:0")
            builder.alpns([net.ALPN])
            builder.secret_key(node.key.private_bytes_raw())
            server = await builder.bind()
        task = asyncio.create_task(net.serve(node, server))
        try:
            if public:
                await asyncio.wait_for(server.online(), 20)
                endpoint = None
            else:
                endpoint = next(
                    a for a in server.bound_sockets() if a.startswith(ip + ":")
                )
            print(json.dumps([endpoint, code]), flush=True)
            peer = (await asyncio.to_thread(sys.stdin.readline)).strip()
            if not peer:
                return
            links.decide(node, sid, links.digest(token), peer, True, True)
            print("approved", flush=True)
            if (await asyncio.to_thread(sys.stdin.readline)).strip() == "revoke":
                assert len(node.activity(sid)) == 2
                node.revoke(sid, peer)
                print("revoked", flush=True)
                await asyncio.to_thread(sys.stdin.readline)
        finally:
            await server.close()
            await task


class ObservedEndpoint:
    """Capture only the path type at connection time, without network addresses."""

    def __init__(self, endpoint):
        self.endpoint = endpoint
        self.selected = []
        self.attempts = 0

    def id(self):
        return self.endpoint.id()

    async def connect(self, addr, alpn):
        self.attempts += 1
        conn = await self.endpoint.connect(addr, alpn)
        self.selected.append(
            next(
                (
                    "relay" if p.is_relay else "ip" if p.is_ip else "other"
                    for p in conn.paths()
                    if p.is_selected
                ),
                "unknown",
            )
        )
        return conn


async def run(alias, public=False):
    cmd = "import pathlib,sys;sys.path.insert(0,str((pathlib.Path.home()/'.local/share/tape-studio/current').resolve()));exec(sys.stdin.readline());asyncio.run(publisher())"
    if public:
        cmd = cmd.replace("publisher()", "publisher(True)")
    process = await asyncio.create_subprocess_exec(
        "ssh",
        "-T",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        _identity(alias),
        'exec "$HOME/.local/share/tape-studio/runtime/bin/python" -I -B -c '
        + shlex.quote(cmd),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )

    async def control(line):
        process.stdin.write((line + "\n").encode())
        await process.stdin.drain()
        return (await asyncio.wait_for(process.stdout.readline(), 35)).decode().strip()

    try:
        endpoint, code = json.loads(
            await control("exec(" + repr(Path(__file__).read_text()) + ")")
        )
        if public:
            assert endpoint is None
        else:
            address(endpoint)
        host, token = links.parse(code)
        with tempfile.TemporaryDirectory() as tmp:
            node = participant(tmp)
            if public:
                client = await net.bind()
            else:
                builder = iroh.EndpointBuilder()
                builder.apply_minimal()
                client = await builder.bind()
            monitored = ObservedEndpoint(client)
            try:
                stats = {}

                async def call(label, body):
                    nonlocal client
                    if public and label in ("approval_read", "exchange"):
                        await client.close()
                        client = await net.bind()
                        monitored.endpoint = client
                    start = time.monotonic()
                    result = await net.call(
                        node,
                        monitored,
                        host,
                        body,
                        addresses=[] if public else [endpoint],
                    )
                    stats[label + "_ms"] = round((time.monotonic() - start) * 1000, 2)
                    return result

                claim = {"join": token, "contact": node.contact}
                assert await call("claim", claim) == {"pending": True}
                stats["claim_attempts"] = monitored.attempts
                assert await control(node.device) == "approved"
                invite = (await call("approval_read", claim))["invite"]
                sid = node.subscribe(
                    "demo",
                    invite,
                    "iroh",
                    consent=True,
                    publisher=host,
                    contribute=True,
                )
                node.publish(
                    sid,
                    kind="finding",
                    text="subscriber reply",
                    agent="owner",
                    source="two",
                    observed=time.time(),
                )
                node.accept(sid, await call("exchange", node.request(sid)))
                assert len(node.activity(sid)) == 2
                assert await control("revoke") == "revoked"
                try:
                    await call("denied", node.request(sid))
                except iroh.IrohError:
                    assert len(monitored.selected) == 4
                    return dict(
                        total_dials=monitored.attempts,
                        fresh_endpoints=public,
                        **stats,
                        frames=2,
                        pending_before_approval=True,
                        refused_after_revoke=True,
                        public_discovery=public,
                        selected_on_connect=monitored.selected,
                    )
                raise AssertionError("Revocation failed")
            finally:
                await client.close()
    finally:
        process.stdin.close()
        await asyncio.wait_for(process.wait(), 10)
        assert process.returncode == 0


if __name__ == "__main__" and len(sys.argv) > 1:
    parser = argparse.ArgumentParser()
    parser.add_argument("alias")
    parser.add_argument(
        "--public-discovery",
        action="store_true",
        help="Use n0 discovery and relays on both computers with temporary endpoint identities",
    )
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args.alias, args.public_discovery)), indent=2))
