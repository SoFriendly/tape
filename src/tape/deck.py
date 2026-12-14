"""TAPE Deck, an owner-only local view of selected personal timelines."""

import argparse
import json
import os
import secrets
import sqlite3
import time
import webbrowser
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from . import antigravity, local_history
from .auto_recall import _SENSITIVE
from .memory import Memory
from .peer import digest, identity, item
from .personal import Personal, _identity
from .review_quotes import candidate
from .session_reports import collect


class SessionView:
    """Keep only structured reports in memory. Re-read changed files on refresh."""

    def __init__(self, project, scope, logs=None, *, review=False):
        self.review = review
        self.project = Path(project).resolve()
        self.scope = _identity(scope)
        self.logs = (
            logs
            if logs is not None
            else {
                "codex": Path.home() / ".codex/sessions",
                "claude": Path.home() / ".claude/projects",
                **{
                    agent: Path.home() / folder
                    for agent, folder in antigravity.ROOTS.items()
                },
            }
        )
        self.cache = {}

    def refresh(self):
        current = {}
        for agent, root in self.logs.items():
            if root.is_symlink() or not root.is_dir():
                continue
            paths = (
                antigravity.transcripts(root)
                if agent in antigravity.ROOTS
                else root.rglob("*.jsonl")
            )
            for path in paths:
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    st = path.stat()
                except FileNotFoundError:
                    continue
                stamp = (st.st_ino, st.st_size, st.st_mtime_ns)
                key = agent, path
                prior = self.cache.get(key)
                if prior is not None and prior[0] == stamp:
                    current[key] = prior
                else:
                    current[key] = (
                        stamp,
                        collect(
                            [path],
                            agent,
                            self.project,
                            user_extractor=candidate if self.review else None,
                        ),
                    )
        self.cache = current

    def rows(self):
        return sorted(
            (row for _, rows in self.cache.values() for row in rows),
            key=lambda row: row["source"]["timestamp"],
        )


def timeline(file):
    with Memory(file, read_only=True) as memory:
        for index in range(len(memory)):
            yield item(memory, index)


def snapshot(sources, detail=None):
    from .drive_review import drafts
    from .machines import MachineTimeline, MachineViews

    coverage = (
        local_history.coverage(sources.home, review=True)
        if isinstance(sources, MachineViews)
        else {}
    )

    watches = {}
    if isinstance(sources, MachineViews):
        from . import camera_watch
        from .machines import peer

        try:
            watches = camera_watch.folders(sources.home)
        except camera_watch.ERRORS:
            pass

        for scope in peer(sources.home, include_shared=True).get("shared", {}):
            coverage.setdefault(scope, {"sessions": 0, "messages": 0})
    machines = {}
    projects = []
    events = []
    missing = []
    for p in sources:
        if isinstance(p, MachineTimeline):
            rows = p.rows()
            projects.append(
                {
                    "scope": p.scope,
                    "name": p.project,
                    **(
                        {"preview_recall": True}
                        if isinstance(sources, MachineViews) and p.remote is None
                        else {}
                    ),
                    **(
                        {"camera_watch": True}
                        if p.remote is None and p.project in watches
                        else {}
                    ),
                    "machine": p.machine,
                    "reports": len(rows),
                    "local_history": coverage.get(p.project)
                    if p.remote is None
                    else None,
                    "drafts": drafts(sources.home, p.project)
                    if isinstance(sources, MachineViews)
                    and p.remote is None
                    and detail is None
                    else [],
                    "recent": p.revisions or [],
                    "available": p.revisions is not None,
                }
            )
            machines[p.machine] = {"updated": p.checked_at, "errors": p.errors}
        elif isinstance(p, SessionView):
            if detail is None:
                p.refresh()
            rows = p.rows()
            if not rows:
                missing.append(p.scope)
        else:
            file = p.root / (sha256(p.timeline.encode()).hexdigest() + ".cart")
            if not file.is_file() or file.is_symlink():
                missing.append(p.scope)
                continue
            rows = timeline(file)
        for index, row in enumerate(rows):
            identity(row)
            key = digest([p.scope, index, row])
            if detail is not None:
                if key == detail:
                    return {
                        "fields": {
                            k: (
                                "[hidden]"
                                if _SENSITIVE.search(k + " " + str(v))
                                else str(v)[:1200]
                            )
                            for k, v in row["state"].items()
                        }
                    }
                continue
            events.append(
                {
                    "id": key,
                    **(
                        {"machine": p.machine} if isinstance(p, MachineTimeline) else {}
                    ),
                    "review": isinstance(p, SessionView)
                    and row["subject"].startswith("review."),
                    "session_report": isinstance(p, SessionView),
                    "scope": p.scope,
                    "subject": row["subject"],
                    "source": row["source"],
                    "index": index,
                    "fingerprint": digest(row["state"]),
                    "empty": not row["state"],
                }
            )
    if detail is not None:
        return None
    events.sort(key=lambda e: e["source"]["timestamp"])
    previous = {}
    for event in events:
        if event["review"]:
            event["status"] = "Review"
            continue
        key = event["scope"], event["subject"]
        old = previous.get(key)
        if old and old["source"]["timestamp"] == event["source"]["timestamp"]:
            old["status"] = event["status"] = "Tied"
        elif event["empty"]:
            event["status"] = "Cleared"
        elif not old or old["status"] == "Tied":
            event["status"] = "Recorded"
        elif old["fingerprint"] != event["fingerprint"]:
            event["status"] = "Changed"
        else:
            event["status"] = "Repeated"
        previous[key] = event
    for event in events:
        del event["fingerprint"], event["empty"]
    return {
        "events": events[::-1],
        "missing": missing,
        **({"machines": machines, "projects": projects} if machines else {}),
    }


def demo(root):
    now = int(time.time())
    sources = [Personal(root, s) for s in ["library", "app", "personal", "campaign"]]
    for n, (idx, subject, key, values) in enumerate(
        [
            (0, "display_bus", "test_status", ["pending", "failed", "passed"]),
            (1, "release_build", "revision", ["r19", "r20", "r21"]),
            (2, "order_42", "delivery_window", ["09–11", "12–14", "15–17"]),
            (3, "vault", "key_count", [3, 2, 1]),
            (0, "display_panel", "mode", ["fast", "clean", "fast"]),
            (1, "reader_sync", "status", ["running", "running", "complete"]),
            (2, "studio_dock", "device", ["tablet", "reader", None]),
            (3, "north_gate", "access", ["closed", "closed", "open"]),
        ]
    ):
        for i in range(6):
            v = values[i // 2 if n % 2 else (i + 1) // 3]
            agent = ["Codex", "Claude", "Hermes", "Game Master"][
                (idx + i // 4) % 4 if idx < 2 else idx
            ]
            sources[idx].observe(
                subject,
                {} if v is None else {key: v},
                agent=agent.replace(" ", "-"),
                session_id=agent + str(n),
                turn=i,
                timestamp=now - ((5 - i) * 3550 + n * 261 + 30),
            )
    return sources


class LocalDeck(HTTPServer):
    export = None
    incoming = None
    subscriptions = None

    def discard(self):
        if self.export is not None:
            self.export.close()
            self.export = None

    def discard_incoming(self):
        if self.incoming:
            self.incoming.close()
            self.incoming = None

    def service_actions(self):
        if self.incoming and self.incoming.expires <= time.monotonic():
            self.discard_incoming()
        if self.export and self.export.expires <= time.monotonic():
            self.discard()

    def server_close(self):
        if self.subscriptions:
            self.subscriptions.close()
        self.discard()
        self.discard_incoming()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, mime, data):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'",
        )
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        return secrets.compare_digest(
            self.headers.get("Authorization", "").encode(),
            ("Bearer " + self.server.key).encode(),
        )

    def conversation_export(self):
        import shutil

        from . import deck_history, transcripts
        from .deck_export import Preview

        server = self.server
        home = server.owner_home
        if (
            home is None
            or not deck_history.owner(home)
            or not transcripts.enabled(home)
        ):
            return self.send(404, "text/plain", b"Unavailable")
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 20000:
                raise ValueError
            req = json.loads(self.rfile.read(size))
            action = req.pop("action")
            if action == "prepare":
                server.discard()
                server.export = Preview(home, **req)
                data = server.export.review()
            else:
                preview = server.export
                if not preview or not secrets.compare_digest(
                    req.pop("token"), preview.token
                ):
                    raise ValueError
                if action == "close":
                    server.discard()
                    data = {}
                elif action == "review":
                    data = preview.review(**req)
                elif action == "download" and req.get("confirmed") is True:
                    file = preview.download(req["format"])
                    with file.open("rb") as stream:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.send_header(
                            "Content-Disposition", f'attachment; filename="{file.name}"'
                        )
                        self.send_header("Content-Length", str(file.stat().st_size))
                        self.end_headers()
                        shutil.copyfileobj(stream, self.wfile)
                    return
                else:
                    raise ValueError
            body = json.dumps(data).encode()
        except Exception:  # noqa: BLE001 - keep local paths and excerpts private
            return self.send(409, "text/plain", b"Unavailable")
        self.send(200, "application/json", body)

    def shared_cart(self):
        from . import deck_history, shared_carts

        server = self.server
        home = server.owner_home
        if not home or not deck_history.owner(home):
            return self.send(404, "text/plain", b"Unavailable")
        try:
            size = int(self.headers.get("Content-Length", 0))
            if self.headers.get("Content-Type") == "application/octet-stream":
                server.discard_incoming()
                server.incoming = shared_carts.Incoming(self.rfile, size)
                data = server.incoming.preview()
            else:
                if not 0 < size <= 4096:
                    raise ValueError
                req = json.loads(self.rfile.read(size))
                if req["action"] == "cancel":
                    if server.incoming and req.get("token") == server.incoming.token:
                        server.discard_incoming()
                    data = {}
                else:
                    data = shared_carts.manage(home, req, server.incoming)
                    if req["action"] == "add":
                        server.discard_incoming()
        except Exception:  # noqa: BLE001 - never echo private paths or foreign input
            return self.send(409, "text/plain", b"Cannot use this conversation copy")
        self.send(200, "application/json", json.dumps(data).encode())

    def import_checkpoint(self):
        from . import deck_history
        from .drive_snapshot import MAX_BLOB, import_checkpoint
        from .drive_stream import Node, require

        home = self.server.owner_home
        if not home or not deck_history.owner(home):
            return self.send(404, "text/plain", b"Unavailable")
        try:
            size = int(self.headers.get("Content-Length", 0))
            require(
                self.headers.get("Content-Type") == "application/octet-stream"
                and 1 < size <= 4096 + MAX_BLOB
            )
            # A bounded JSON line followed by the original encrypted bytes.
            line = self.rfile.readline(min(4096, size))
            require(line.endswith(b"\n") and 0 < size - len(line) <= MAX_BLOB)
            req = json.loads(line)
            require(req.get("consent") is True)
            blob = self.rfile.read(size - len(line))
            require(len(blob) == size - len(line))
            result = import_checkpoint(
                Node(home), req["stream"], blob, req["password"], consent=True
            )
        except Exception:  # noqa: BLE001 - never return passphrases, paths or checkpoint data
            return self.send(
                409, "text/plain", b"Checkpoint unavailable or incompatible"
            )
        return self.send(200, "application/json", json.dumps(result).encode())

    def do_POST(self):
        # Search terms and excerpts stay out of URLs and request logs.
        if (
            self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
            or not self.authorized()
        ):
            return self.send(403, "text/plain", b"Forbidden")
        if self.path == "/shared-carts":
            return self.shared_cart()
        if self.path == "/subscriptions/import":
            return self.import_checkpoint()
        if self.path == "/conversation-export":
            return self.conversation_export()
        if self.path in ("/library", "/team", "/subscriptions"):
            from . import deck_history

            if self.server.owner_home is None:
                return self.send(404, "text/plain", b"Not found")
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 1 <= size <= 4096:
                    raise ValueError
                request = json.loads(self.rfile.read(size))
                if not isinstance(request, dict):
                    raise TypeError
                if self.path == "/subscriptions":
                    from .drive_service import Service

                    if not self.server.subscriptions:
                        self.server.subscriptions = Service(self.server.owner_home)

                    if request.get("action") == "checkpoint":
                        from .drive_snapshot import snapshot

                        if request.get("consent") is not True or not deck_history.owner(
                            self.server.owner_home
                        ):
                            raise ValueError
                        blob = snapshot(
                            self.server.subscriptions.node,
                            request["stream"],
                            request["password"],
                        )
                        return self.send(200, "application/octet-stream", blob)

                    def handler(home, req):
                        return self.server.subscriptions.handle(req)
                else:
                    handler = (
                        deck_history.browse
                        if self.path == "/library"
                        else deck_history.team
                    )
                result = handler(self.server.owner_home, request)
                body = json.dumps(result, allow_nan=False).encode()
            except Exception:  # noqa: BLE001 - never disclose local paths or archive text
                return self.send(409, "text/plain", b"Unavailable")
            return self.send(200, "application/json", body)
        if self.path in ("/pin-preview", "/pin") and self.server.pin_root is not None:
            return self.save_quote()
        if self.path in ("/drive-preview", "/drive-download"):
            from . import drive_review
            from .machines import MachineViews

            if not isinstance(self.server.sources, MachineViews):
                return self.send(404, "text/plain", b"Not found")
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 1 <= size <= 4096:
                    raise ValueError
                req = json.loads(self.rfile.read(size))
                fields = {"scope", "key", "audience", "subject", "field", "summary"}
                auto = isinstance(req, dict) and req.get("draft") is True
                if auto:
                    del req["draft"]
                if self.path == "/drive-download":
                    if not isinstance(req.get("approval"), str):
                        raise ValueError
                    fields.add("approval")
                if not isinstance(req, dict) or set(req) != fields:
                    raise ValueError
                if self.path == "/drive-preview":
                    preview = (
                        drive_review.approve_draft if auto else drive_review.prepare
                    )
                    card = preview(self.server.sources.home, **req)
                    return self.send(200, "application/json", json.dumps(card).encode())
                download = drive_review.approve_draft if auto else drive_review.download
                blob = download(self.server.sources.home, **req)
            except (OSError, TypeError, ValueError, KeyError, sqlite3.Error):
                return self.send(409, "text/plain", b"Check fields and review again")
            return self.send(200, "application/octet-stream", blob)
        if self.path in ("/approved-list", "/approved-preview", "/approved-confirm"):
            from .approved import recall, review
            from .corrections import Superseded
            from .machines import MachineViews
            from .paired_topics import destination

            if not isinstance(self.server.sources, MachineViews):
                return self.send(404, "text/plain", b"Not found")
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 1 <= size <= 2048:
                    raise ValueError
                req = json.loads(self.rfile.read(size))
                if not isinstance(req, dict):
                    raise TypeError
                home = self.server.sources.home
                if self.path == "/approved-list":
                    if set(req) != {"scope"}:
                        raise ValueError
                    data = recall(home, req["scope"], owner=True)
                    data["destination"] = (destination(home, req["scope"]) or {}).get(
                        "machine"
                    )
                else:
                    fields = {"scope", "topic", "key", "automatic"}
                    if "by_revision" in req:
                        fields.add("by_revision")
                    if "report_key" in req:
                        fields.add("report_key")
                    if "variants" in req:
                        fields.add("variants")
                    if self.path == "/approved-confirm":
                        fields.add("approval")
                        if not isinstance(req.get("approval"), str):
                            raise ValueError
                    if set(req) not in (
                        fields,
                        fields | {"share", "keep"},
                        fields | {"share", "keep", "retain"},
                        fields | {"share", "keep", "retain", "context_key"},
                        fields
                        | {"share", "keep", "retain", "context_key", "recording_key"},
                        fields
                        | {
                            "share",
                            "keep",
                            "retain",
                            "retain_history",
                            "context_key",
                            "recording_key",
                        },
                    ):
                        raise ValueError
                    data = review(home, **req)
            except Superseded as change:
                return self.send(
                    409,
                    "application/json",
                    json.dumps(
                        {
                            "later": {
                                "review_key": change.key,
                                "source": {"session": change.session},
                            }
                        }
                    ).encode(),
                )
            except (OSError, TypeError, ValueError, KeyError, sqlite3.Error):
                return self.send(409, "text/plain", b"Check source and preview again")
            return self.send(200, "application/json", json.dumps(data).encode())
        if self.path in (
            "/local-history",
            "/local-preview",
            "/local-through",
            "/local-session-link",
            "/local-search",
            "/local-camera",
            "/local-recall",
        ):
            from .machines import MachineViews

            if not isinstance(self.server.sources, MachineViews):
                return self.send(404, "text/plain", b"Not found")
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if (
                    not 1
                    <= size
                    <= (
                        8192
                        if self.path
                        in ("/local-recall", "/local-history", "/local-search")
                        else 2048
                    )
                ):
                    raise ValueError
                req = json.loads(self.rfile.read(size))
                if self.path == "/local-recall":
                    from .studio import preview_recall

                    if not isinstance(req, dict) or set(req) != {
                        "scope",
                        "question",
                        "search",
                    }:
                        raise ValueError
                    data = preview_recall(self.server.sources.home, **req)
                    return self.send(
                        200,
                        "application/json",
                        json.dumps(data, allow_nan=False).encode(),
                    )
                if self.path == "/local-camera":
                    from . import camera_watch

                    if not isinstance(req, dict) or set(req) != {
                        "scope",
                        "offset",
                        "history",
                    }:
                        raise ValueError
                    try:
                        data = camera_watch.browse(self.server.sources.home, **req)
                    except camera_watch.ERRORS:
                        return self.send(404, "text/plain", b"No local camera history")
                    return self.send(200, "application/json", json.dumps(data).encode())
                if self.path == "/local-session-link":
                    from .session_links import review as link_review

                    if not isinstance(req, dict) or set(req) != {
                        "session",
                        "scope",
                        "approval",
                    }:
                        raise ValueError
                    data = link_review(self.server.sources.home, **req)
                    return self.send(200, "application/json", json.dumps(data).encode())
                if self.path == "/local-search":
                    from . import private_search

                    fields = {"query", "cue", "offset", "as_of"}
                    if not isinstance(req, dict) or set(req) not in (
                        fields,
                        fields | {"earlier"},
                        fields | {"earlier", "earlier_mode"},
                        fields | {"earlier", "earlier_mode", "unassigned"},
                    ):
                        raise ValueError
                    data = private_search.browse(self.server.sources.home, **req)
                    return self.send(200, "application/json", json.dumps(data).encode())
                if self.path == "/local-through":
                    if not isinstance(req, dict) or set(req) != {
                        "scope",
                        "session",
                        "key",
                    }:
                        raise ValueError
                    data = local_history.through_message(
                        self.server.sources.home, **req
                    )
                    return self.send(200, "application/json", json.dumps(data).encode())
                if self.path == "/local-preview":
                    if not isinstance(req, dict) or set(req) != {
                        "scope",
                        "session",
                        "key",
                        "image",
                    }:
                        raise ValueError
                    frame = local_history.preview(self.server.sources.home, **req)
                    return self.send(200, "image/png", frame)
                if not isinstance(req, dict):
                    raise TypeError
                if set(req) == {"scope", "key", "session"} and isinstance(
                    req["session"], str
                ):
                    data = local_history.review_message(self.server.sources.home, **req)
                    return self.send(
                        200,
                        "application/json",
                        json.dumps(data, allow_nan=False).encode(),
                    )
                outcome = req.pop("outcome", "")
                excerpts = req.pop("excerpts", False)
                prioritize = req.pop("prioritize", False)
                ranking = req.pop("ranking", "literal")
                recordings = req.pop("recordings", False)
                as_of = req.pop("as_of", "")
                if set(req) not in (
                    {"scope", "query", "offset"},
                    {"scope", "query", "offset", "dialogue"},
                    {"scope", "query", "offset", "dialogue", "review"},
                    {"scope", "query", "offset", "dialogue", "review", "cited"},
                    {
                        "scope",
                        "query",
                        "offset",
                        "dialogue",
                        "review",
                        "cited",
                        "visual",
                    },
                ):
                    raise ValueError
                data = local_history.browse(
                    self.server.sources.home,
                    outcome=outcome,
                    prioritize=prioritize,
                    ranking=ranking,
                    recordings=recordings,
                    as_of=as_of,
                    excerpts=excerpts,
                    **req,
                )
            except (
                ValueError,
                TypeError,
                OSError,
                KeyError,
                sqlite3.Error,
                RuntimeError,
            ):
                return self.send(400, "text/plain", b"Check local project and query")
            return self.send(200, "application/json", json.dumps(data).encode())
        if self.path != "/search":
            return self.send(404, "text/plain", b"Not found")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 1 <= n <= 512:
                raise ValueError
            term = self.rfile.read(n).decode().strip().casefold()
            if not term:
                raise ValueError
        except ValueError:
            return self.send(400, "text/plain", b"Invalid query")
        ids = []
        for source in self.server.sources:
            if isinstance(source, SessionView) and source.review:
                for i, row in enumerate(source.rows()):
                    if (
                        row["subject"].startswith("review.")
                        and term in row["state"]["user quote"].casefold()
                    ):
                        ids.append(digest([source.scope, i, row]))
        self.send(200, "application/json", json.dumps(ids).encode())

    def save_quote(self):
        from .pins import pin

        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= 1024:
                raise ValueError
            request = json.loads(self.rfile.read(size))
            if not isinstance(request, dict):
                raise TypeError
            fields = {"scope", "key", "kind", "topic", "clear"}
            if self.path == "/pin":
                fields.add("approval")
                if not isinstance(request.get("approval"), str):
                    raise ValueError
            if set(request) != fields:
                raise ValueError
            scope = request.pop("scope")
            source = next(
                p
                for p in self.server.sources
                if isinstance(p, SessionView) and p.scope == scope
            )
            data = pin(source, self.server.pin_root, **request)
        except (ValueError, TypeError, StopIteration, KeyError, OSError):
            return self.send(409, "text/plain", b"Check topic, source and approval")
        self.send(200, "application/json", json.dumps(data).encode())

    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            return self.send(403, "text/plain", b"Forbidden")
        ui = Path(__file__).with_name("deck_ui")
        assets = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/deck.js": ("deck.js", "text/javascript"),
            "/deck.css": ("deck.css", "text/css"),
        }
        if self.path in assets:
            filename, mime = assets[self.path]
            return self.send(200, mime, (ui / filename).read_bytes())
        if not self.authorized():
            return self.send(403, "text/plain", b"Forbidden")
        try:
            if self.path == "/api":
                from . import deck_history, transcripts

                owner = self.server.owner_home
                data = snapshot(self.server.sources) | {
                    "full_history": owner is not None and transcripts.enabled(owner),
                    "team": owner is not None
                    and deck_history.settings(owner)["mode"] == "team",
                    "demo": self.server.demo,
                    "library": self.server.owner_home is not None,
                    "incoming": self.server.incoming.preview()
                    if owner and self.server.incoming
                    else None,
                    "pins": self.server.pin_root is not None,
                    "review": any(
                        isinstance(p, SessionView) and p.review
                        for p in self.server.sources
                    ),
                    "worm": self.server.worm is not None,
                }
            elif self.path.startswith("/record/") and len(self.path) == 72:
                data = snapshot(self.server.sources, self.path[8:])
            elif self.path == "/worm" and self.server.worm:
                from .github import History
                from .worm import scan

                repo, project, archive = self.server.worm
                history = History.load(archive)
                try:
                    data = scan(history, project, repo)
                finally:
                    history.db.close()
            else:
                data = None
        except Exception:  # noqa: BLE001 - avoid sending private paths and parse details
            return self.send(503, "text/plain", b"Source unavailable")
        if data is None:
            return self.send(404, "text/plain", b"Not found")
        self.send(200, "application/json", json.dumps(data, allow_nan=False).encode())


def server(sources, *, sample=False, worm=None, pin_root=None, owner_home=None):
    http = LocalDeck(("127.0.0.1", 0), Handler)
    http.owner_home = None if sample else owner_home
    if http.owner_home and (http.owner_home / "subscriptions/streams.sqlite").is_file():
        from .deck_history import owner
        from .drive_service import Service

        if owner(http.owner_home):
            http.subscriptions = Service(http.owner_home)
    http.pin_root = pin_root
    http.key = secrets.token_urlsafe(32)
    http.sources = sources
    http.demo = sample
    http.worm = worm
    return http


def main(argv=None, *, prog=None, machine_views=None, owner_home=None):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--open-cart", type=Path)
    parser.add_argument(
        "--project",
        nargs=2,
        action="append",
        metavar=("CWD", "SCOPE"),
        help="Watch local Codex and Claude terminal reports in memory for an exact working directory",
    )
    parser.add_argument("--source", nargs=2, action="append", metavar=("ROOT", "SCOPE"))
    parser.add_argument(
        "--worm", nargs=3, metavar=("REPO", "PROJECT", "TRUSTED_ARCHIVE")
    )
    parser.add_argument(
        "--review",
        action="store_true",
        help="Include selected private user quotes from all --project sources for local review only",
    )
    parser.add_argument(
        "--pin-root",
        type=Path,
        help="Allow confirmed quotes to be saved to this private Personal root, using the project scope",
    )
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if args.pin_root is not None:
        if not args.review:
            parser.error("--pin-root requires --review")
        os.umask(0o077)
    if args.review and not args.project:
        parser.error("--review requires --project")
    if not (args.demo or args.project or args.source or machine_views):
        parser.error("Choose --demo, --source or --project")
    if args.demo and (args.worm or args.project or args.source):
        parser.error("Keep generated demo and private data separate")
    with TemporaryDirectory() as tmp:
        sources = (
            demo(Path(tmp))
            if args.demo
            else [Personal(Path(p), s) for p, s in args.source or []]
        )

        for cwd, scope in args.project or []:
            if not Path(cwd).is_dir():
                parser.error("Choose an existing project directory")
            if args.pin_root is not None and args.pin_root.resolve().is_relative_to(
                Path(cwd).resolve()
            ):
                parser.error("Keep the private pin root outside the selected projects")
            sources.append(SessionView(cwd, scope, review=args.review))
        if len({s.scope for s in sources}) != len(sources):
            parser.error("Use one source per distinct scope")
        if machine_views is not None:
            if sources:
                parser.error("Use machine views separately")
            sources = machine_views
        with server(
            sources,
            sample=args.demo,
            worm=args.worm,
            pin_root=args.pin_root,
            owner_home=owner_home,
        ) as http:
            if args.open_cart:
                from . import deck_history, shared_carts

                path = args.open_cart
                if not http.owner_home or not deck_history.owner(http.owner_home):
                    parser.error("Open a conversation copy in your local Deck")
                try:
                    if not path.is_file() or path.is_symlink():
                        raise ValueError
                    with path.open("rb") as file:
                        http.incoming = shared_carts.Incoming(
                            file, os.fstat(file.fileno()).st_size
                        )
                except Exception:  # noqa: BLE001 - keep private details out of the terminal
                    parser.error("Expected a Deck conversation export up to 128 MiB")
            url = f"http://127.0.0.1:{http.server_port}/#{http.key}"
            if args.no_browser or not webbrowser.open(url):
                print(url, flush=True)
            try:
                http.serve_forever()
            except KeyboardInterrupt:
                pass
