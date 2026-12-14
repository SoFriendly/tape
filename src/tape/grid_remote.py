"""Read immutable grid snapshots over authenticated loopback HTTP."""

import hashlib
import os
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .grid import GridReader
from .shared import _credentials


class _Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass

    def do_GET(self):
        key = hashlib.sha256(self.headers.get("Authorization", "").encode()).digest()
        host = self.server
        if key not in host.agents:
            return self.send_error(401)
        if self.path == "/index":
            data = host.manifest
            status = 200
        elif self.path == "/archive":
            if self.headers.get("If-Match") != host.tag:
                return self.send_error(412)
            pair = host.blocks.get(self.headers.get("Range"))
            if pair is None:
                return self.send_error(416)
            start, length = pair
            data = os.pread(host.snapshot.file.fileno(), length, start)
            if len(data) != length:
                return self.send_error(503)
            status = 206
        else:
            return self.send_error(404)
        self.send_response(status)
        if status == 206:
            self.send_header(
                "Content-Range", f"bytes {start}-{start + length - 1}/{host.size}"
            )
        self.send_header("ETag", host.tag)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        host.send_payload(self.wfile, data)


class SnapshotServer(ThreadingHTTPServer):
    """Serve a pinned local GridReader. Keep it open until server shutdown."""

    daemon_threads = False

    def __init__(self, snapshot, agents, port=0):
        self.agents = _credentials(agents)
        if any(
            set(cfg) != {"token", "mode", "full_archive"}
            or cfg["mode"] != "read"
            or cfg["full_archive"] is not True
            for cfg in agents.values()
        ):
            raise ValueError(
                "Snapshot access requires explicit full archive read permission"
            )
        self.snapshot = snapshot
        self.manifest = snapshot.export_index()
        self.tag = '"' + hashlib.sha256(self.manifest).hexdigest() + '"'
        self.size = os.fstat(snapshot.file.fileno()).st_size
        self.blocks = {
            f"bytes={start}-{start + v + s - 1}": (start, v + s)
            for start, v, s, _ in snapshot.entries
        }
        super().__init__(("127.0.0.1", port), _Handler)

    def send_payload(self, stream, data):
        stream.write(data)


def open_snapshot(port, token, *, timeout=10):
    """Fetch a directory now and one complete block per subsequent cache miss."""

    def get(path, headers, expected):
        conn = HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.request(
                "GET", path, headers={"Authorization": "Bearer " + token, **headers}
            )
            response = conn.getresponse()
            if response.status != expected:
                raise ValueError(f"Snapshot request returned HTTP {response.status}")
            return response.read(), response.getheader("ETag")
        finally:
            conn.close()

    manifest, tag = get("/index", {}, 200)
    if tag != '"' + hashlib.sha256(manifest).hexdigest() + '"':
        raise ValueError("Invalid snapshot tag")

    def read_at(start, length):
        data, current = get(
            "/archive",
            {"If-Match": tag, "Range": f"bytes={start}-{start + length - 1}"},
            206,
        )
        if current != tag:
            raise ValueError("Changed snapshot")
        return data

    return GridReader.from_index(manifest, read_at)
