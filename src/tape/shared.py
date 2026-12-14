"""Loopback-only agent API. Each service instance owns one shared trust boundary."""

import argparse
import base64
import hashlib
import json
import os
import sqlite3
import time
from contextlib import ExitStack, closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Lock

import numpy as np
from PIL import Image

from .live import VIEW, LiveTape, LossyPictureError


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass

    def reply(self, status, payload):
        data = json.dumps(payload, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def stream(self, page, limit):
        # HTTP/1.0 close framing. Never hold the tape lock during network I/O.
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            while not self.server.stopping:
                line = json.dumps(page, allow_nan=False, separators=(",", ":"))
                self.wfile.write(line.encode() + b"\n")
                if page["status"] != "ok" or page["truncated"]:
                    return
                page = self.server.catch_up(
                    cursor=page["cursor"], limit=limit, wait_ms=5000
                )
        except (OSError, RuntimeError, ValueError, KeyError, sqlite3.Error):
            # Once headers are sent a broken stream must end, never send a second response.
            return

    def do_POST(self):
        credential = self.headers.get("Authorization", "")
        identity = self.server.agents.get(hashlib.sha256(credential.encode()).digest())
        if not identity:
            return self.reply(401, {"error": "unauthorized"})
        name, mode = identity
        grid = isinstance(self.server, GridServer)
        if grid and self.path != "/v1/observe":
            return self.reply(404, {"error": "unknown endpoint"})
        if self.path == "/v1/fact" and not self.server.follow:
            return self.reply(404, {"error": "not a visual campaign"})
        if not grid and self.path not in (
            "/v1/fact",
            "/v1/remember",
            "/v1/remember_many",
            "/v1/find",
            "/v1/recall",
            "/v1/event",
            "/v1/catch_up",
            "/v1/stream",
            "/v1/picture",
        ):
            return self.reply(404, {"error": "unknown endpoint"})
        if self.path in ("/v1/remember", "/v1/remember_many") and (
            mode != "write" or self.server.read_only
        ):
            return self.reply(403, {"error": "read only"})
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error": "expected application/json"})
        tape = self.server.tape
        try:
            length = int(self.headers.get("Content-Length", "-1"))
            maximum = (
                2300000
                if self.path == "/v1/remember" and tape.codec == "hybrid"
                else 65536
            )
            if self.path == "/v1/remember_many":
                maximum = 65536 + 24576 * tape.batch
            if not 0 <= length <= maximum:
                return self.reply(413, {"error": "invalid body size"})
            body = json.loads(self.rfile.read(length).decode())
            if not isinstance(body, dict):
                raise TypeError()
            if grid:
                return self.reply(200, self.server.observe(name, **body))
            if self.path not in ("/v1/catch_up", "/v1/stream"):
                self.server.refresh()
            if self.path == "/v1/remember":
                if "image" in body:
                    raise ValueError()
                rgb = body.pop("rgb_base64", None)
                if rgb is not None:
                    if not isinstance(rgb, str) or tape.codec != "hybrid":
                        raise ValueError()
                    pixels = base64.b64decode(rgb, validate=True)
                    if len(pixels) != VIEW[0] * VIEW[1] * 3:
                        raise ValueError()
                    body["image"] = Image.frombytes("RGB", VIEW, pixels)
                result = {"id": tape.put(agent=name, **body)}
            elif self.path == "/v1/remember_many":
                records = body.get("records")
                if not isinstance(records, list) or any(
                    not isinstance(pair, list) or len(pair) != 2 for pair in records
                ):
                    raise ValueError()
                result = {"ids": tape.put_many(agent=name, **body)}
            elif self.path == "/v1/fact":
                with tape.cv:
                    result = self.server.reader.fact(**body)
            elif self.path == "/v1/picture":
                buf = BytesIO()
                tape.picture(**body).save(buf, format="PNG")
                result = {"png_base64": base64.b64encode(buf.getvalue()).decode()}
            elif self.path in ("/v1/catch_up", "/v1/stream"):
                if self.path == "/v1/stream" and "wait_ms" in body:
                    raise ValueError()
                result = self.server.catch_up(**body)
            elif self.path == "/v1/event":
                if not isinstance(tape, LiveTape):
                    return self.reply(404, {"error": "unavailable timeline"})
                result = tape.recall_event(**body)
            elif self.path == "/v1/find":
                result = {"matches": tape.find(**body)}
                if not result["matches"] and body.get("concept"):
                    result["available_concepts"] = tape.concepts()
            else:
                result = tape.recall(**body)
        except KeyError:
            return self.reply(404, {"error": "missing or expired memory"})
        except LossyPictureError:
            return self.reply(409, {"error": "Requested pixels include lossy HEVC"})
        except (ValueError, TypeError, RecursionError):
            return self.reply(400, {"error": "invalid arguments or oversized memory"})
        except Exception:  # noqa: BLE001 - keep internal errors out of client responses
            return self.reply(503, {"error": "memory unavailable"})
        if self.path == "/v1/stream":
            return self.stream(result, body.get("limit", 20))
        self.reply(200, result)


def _credentials(agents):
    credentials = {}
    if not isinstance(agents, dict) or not agents:
        raise ValueError("Expected agent credentials")
    for name, config in agents.items():
        if not isinstance(config, dict):
            raise TypeError("Expected agent configuration")
        token = config.get("token")
        mode = config.get("mode")
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= 100
            or mode not in ("read", "write")
            or not isinstance(token, str)
            or len(token) < 32
            or not token.isascii()
            or not token.isprintable()
            or " " in token
        ):
            raise ValueError("Invalid agent credentials")
        key = hashlib.sha256(("Bearer " + token).encode()).digest()
        if key in credentials:
            raise ValueError("Duplicate token")
        credentials[key] = (name, mode)
    return credentials


class GridServer(ThreadingHTTPServer):
    """Read-only point queries over a static or live observer history."""

    daemon_threads = False

    def __init__(self, tape, agents, port=0):
        from .grid_stream import GridFollower

        if not isinstance(tape, GridFollower) and tape.origins is None:
            raise ValueError("Grid sharing requires world coordinates")
        self.tape = tape
        self.lock = Lock()
        self.agents = _credentials(agents)
        self.permissions = {}
        rows, cols = tape.layout
        for name, config in agents.items():
            views = config.get("views")
            through = config.get("through")
            if (
                config["mode"] != "read"
                or not isinstance(views, list)
                or not views
                or (
                    "through" in config
                    and (type(through) is not int or not 0 <= through < len(tape))
                )
                or set(config) - {"mode", "token", "views", "through"}
            ):
                raise ValueError("Expected explicit read-only grid permissions")
            allowed = np.zeros(tape.layout, dtype=bool)
            for pair in views:
                if (
                    not isinstance(pair, list)
                    or len(pair) != 2
                    or any(type(i) is not int for i in pair)
                    or not 0 <= pair[0] < rows
                    or not 0 <= pair[1] < cols
                ):
                    raise ValueError("Invalid observer coordinates")
                allowed[tuple(pair)] = True
            self.permissions[name] = (allowed, through)
        super().__init__(("127.0.0.1", port), Handler)

    def observe(self, name, /, *, x, y, mode="exact", turn=None):
        allowed, through = self.permissions[name]
        if through is None:
            with self.lock:
                through = len(self.tape) - 1
        if turn is None and through >= 0:
            turn = through
        if (
            mode not in ("exact", "last")
            or type(x) is not int
            or type(y) is not int
            or (
                turn is not None and (type(turn) is not int or not 0 <= turn <= through)
            )
        ):
            raise ValueError("Invalid observation request")
        if turn is None:
            return {"mode": mode, "observation": None}
        # File cursor and decoded block cache are shared between HTTP threads.
        with self.lock:
            hit = self.tape._reports(x, y, turn, exact=mode == "exact", allowed=allowed)
        observation = None
        if hit is not None:
            when, reports = hit
            observation = {
                "turn": when,
                "reports": [
                    {"row": r, "column": c, "label": label}
                    for (r, c), label in reports.items()
                ],
            }
        return {"mode": mode, "observation": observation}


class SharedServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, tape, agents, port=0, *, follow=False):
        self.tape = tape
        self.read_only = getattr(tape, "read_only", False)
        if follow and not self.read_only:
            raise ValueError("Following requires a read-only campaign")
        self.follow = follow
        if follow:
            from .visual_game import VisualGame

            self.reader = VisualGame(tape).reader
        self.stopping = False
        self.agents = _credentials(agents)
        if any("views" in config or "through" in config for config in agents.values()):
            raise ValueError("Camera permissions require --grid")
        super().__init__(("127.0.0.1", port), Handler)

    def refresh(self):
        if self.follow:
            try:
                if self.tape.advance(None):
                    with self.tape.cv:
                        self.tape.cv.notify_all()
            except (ValueError, KeyError) as exc:
                raise RuntimeError("Could not advance campaign") from exc

    def catch_up(self, *, wait_ms=0, **request):
        """Follow a filtered cursor without keeping a database transaction open."""
        if type(wait_ms) is not int or not 0 <= wait_ms <= 5000:
            raise ValueError("Expected 0..5000 milliseconds")
        deadline = time.monotonic() + wait_ms / 1000
        tape = self.tape
        while True:
            self.refresh()
            page = tape.catch_up(**request)
            if (
                page["status"] != "ok"
                or page["records"]
                or page["truncated"]
                or page["more"]
                or (request.get("cursor") or {}).get("through") is not None
            ):
                return page
            after = page["cursor"]["after"]
            with tape.cv:
                remaining = deadline - time.monotonic()
                if self.stopping or remaining <= 0:
                    return page
                # A local writer signals commits. External writers use another
                # process, so poll for them only while a client is waiting.
                tape.cv.wait_for(
                    lambda after=after: (
                        self.stopping or tape.closed or tape.error or tape.last > after
                    ),
                    timeout=min(remaining, 0.05) if self.follow else remaining,
                )
                if self.stopping:
                    return page
            request = {"cursor": page["cursor"], "limit": request.get("limit", 20)}

    def server_close(self):
        with self.tape.cv:
            self.stopping = True
            self.tape.cv.notify_all()
        super().server_close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--codec",
        choices=["hevc", "packed", "splice", "zstd", "hybrid"],
        default="hevc",
    )
    parser.add_argument(
        "--batch-size", type=int, choices=range(1, 65), metavar="1..64", default=8
    )
    parser.add_argument(
        "--exact-box",
        type=int,
        nargs=4,
        metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
        help="Preserve this RGB rectangle in hybrid mode",
    )
    parser.add_argument("--port", type=int, default=8765)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument(
        "--follow-visual",
        metavar="PATH",
        help="Serve committed turns from another process’s visual campaign read-only",
    )
    sources.add_argument(
        "--grid",
        metavar="PATH",
        help="Serve authorized views of an indexed grid read-only",
    )
    sources.add_argument(
        "--snapshot",
        metavar="PATH",
        help="Share an entire immutable grid with full_archive readers",
    )
    sources.add_argument(
        "--follow-grid",
        metavar="PATH",
        help="Follow committed observer blocks read-only",
    )
    sources.add_argument("--database", help="Keep all memories in this SQLite file")
    args = parser.parse_args()
    if args.follow_visual == "":
        parser.error("Expected a visual campaign path")
    if args.database and Path(args.database).is_file():
        from .grid_stream import _APPLICATION as GRID_ID
        from .grid_stream import _JOURNAL as GRID_JOURNAL_ID
        from .visual_game import _APPLICATION

        uri = Path(args.database).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            if app_id in (GRID_ID, GRID_JOURNAL_ID):
                parser.error("Use --follow-grid for a grid stream")
            if app_id == _APPLICATION:
                parser.error("Use --follow-visual to read an existing visual campaign")
    try:
        agents = json.loads(os.environ["TAPE_AGENTS"])
        _credentials(agents)
    except (KeyError, TypeError, ValueError):
        parser.error("Set TAPE_AGENTS to a JSON object with each agent’s token and mode")
    with ExitStack() as stack:
        if args.snapshot is not None:
            from .grid import GridReader
            from .grid_remote import SnapshotServer

            tape = stack.enter_context(GridReader(args.snapshot))
            server = stack.enter_context(SnapshotServer(tape, agents, args.port))
        elif args.follow_grid is not None:
            from .grid_stream import GridFollower

            tape = stack.enter_context(GridFollower(args.follow_grid))
            server = stack.enter_context(GridServer(tape, agents, args.port))
        elif args.grid is not None:
            from .grid import GridReader

            tape = stack.enter_context(GridReader(args.grid))
            server = stack.enter_context(GridServer(tape, agents, args.port))
        elif args.follow_visual:
            from .visual_game import visual_game

            tape = stack.enter_context(
                visual_game(args.follow_visual, read_only=True)
            ).tape
        else:
            tape = stack.enter_context(
                LiveTape(
                    args.database or ":memory:",
                    codec=args.codec,
                    exact_box=args.exact_box,
                    batch_size=args.batch_size,
                    max_segments=None if args.database else 128,
                )
            )
        if args.grid is None and args.follow_grid is None and args.snapshot is None:
            server = stack.enter_context(
                SharedServer(tape, agents, args.port, follow=bool(args.follow_visual))
            )
        print(f"TAPE listening on http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
