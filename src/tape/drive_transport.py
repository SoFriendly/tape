"""One bounded project delta per mutually authenticated TLS connection."""

import base64
import ipaddress
import json
import socket
import socketserver
import ssl
import struct
import threading
import time
from contextlib import contextmanager

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser

from .drive_stream import VERSION, certificate, encode, require

LIMIT = 600 * 1024


def address(endpoint):
    """Only explicit numeric local, private LAN or tailnet addresses."""
    host, sep, port = endpoint.rpartition(":")
    require(sep and port.isascii() and port.isdecimal() and 1024 <= int(port) <= 65535)
    ip = ipaddress.IPv4Address(host)
    require(
        any(
            ip in ipaddress.ip_network(prefix)
            for prefix in (
                "127.0.0.0/8",
                "10.0.0.0/8",
                "172.16.0.0/12",
                "192.168.0.0/16",
                "100.64.0.0/10",
            )
        )
    )
    return str(ip), int(port)


def _context(node, *, server, contacts):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(node.pem)
    ctx.set_alpn_protocols([VERSION])
    if server:
        ctx.num_tickets = 0
    for contact in contacts:
        cert, _ = certificate(contact)
        ctx.load_verify_locations(cadata=cert.public_bytes(ser.Encoding.PEM).decode())
    return ctx


def _identity(channel):
    require(channel.selected_alpn_protocol() == VERSION)
    cert = x509.load_der_x509_certificate(channel.getpeercert(binary_form=True))
    return cert.public_key().public_bytes_raw().hex()


def _send(channel, data):
    raw = encode(data)
    require(len(raw) <= LIMIT)
    channel.sendall(struct.pack("!I", len(raw)) + raw)
    return len(raw) + 4


def _receive(channel):
    with channel.makefile("rb") as file:
        header = file.read(4)
        require(len(header) == 4)
        size = struct.unpack("!I", header)[0]
        require(0 < size <= LIMIT)
        raw = file.read(size)
        require(len(raw) == size)
        return json.loads(raw), size + 4


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        node = self.server.node
        self.request.settimeout(5)
        with node.db() as db:
            contacts = [
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT certificate FROM members WHERE active=1"
                )
            ]
        if not contacts:
            return
        ctx = _context(node, server=True, contacts=contacts)
        with ctx.wrap_socket(self.request, server_side=True) as tls:
            device = _identity(tls)
            request, _ = _receive(tls)
            reply = node.exchange(device, request)
            _send(tls, reply)


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, node, addr):
        self.node = node
        self.slots = threading.BoundedSemaphore(12)
        super().__init__(addr, _Handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, *args):
        try:
            super().process_request_thread(*args)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # Do not expose request content, filesystem paths or grant existence.
        self.errors += 1

    errors = 0


@contextmanager
def listen(node, endpoint="127.0.0.1:0"):
    addr = ("127.0.0.1", 0) if endpoint == "127.0.0.1:0" else address(endpoint)
    with _Server(node, addr) as server:
        worker = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        worker.start()
        try:
            yield f"{server.server_address[0]}:{server.server_address[1]}"
        finally:
            server.shutdown()
            worker.join()


def sync(node, stream, *, rounds=16):
    """Commit each verified page separately. A disconnect leaves pending writes intact."""
    with node.db() as db:
        profile = node.profile(db, stream)
        addr = address(profile["endpoint"])
        contact = profile["certificate"]
    ctx = _context(node, server=False, contacts=[contact])
    stats = {"received": 0, "sent": 0, "frames": 0, "rounds": 0}
    start = time.monotonic()
    try:
        for _ in range(rounds):
            request = node.request(stream)
            with (
                socket.create_connection(addr, timeout=5) as conn,
                ctx.wrap_socket(conn, server_hostname="drive.tape.invalid") as tls,
            ):
                require(tls.getpeercert(binary_form=True) == base64.b64decode(contact))
                stats["sent"] += _send(tls, request)
                result, size = _receive(tls)
            more = node.accept(stream, result)
            stats["rounds"] += 1
            stats["received"] += size
            stats["frames"] += len(result["frames"])
            if not more:
                break
        stats["elapsed_ms"] = round((time.monotonic() - start) * 1000, 2)
        return stats
    except Exception:
        with node.db(True) as db:
            db.execute(
                "UPDATE streams SET status='offline or refused' WHERE id=? AND active=1",
                (stream,),
            )
        raise
