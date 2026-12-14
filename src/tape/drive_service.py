"""Owner-only subscription controls. Agents receive no settings or write methods."""

import asyncio
import fcntl
import importlib.util
import os
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

from . import (
    catalog,
    deck_history,
    drive_activity,
    drive_background,
    drive_links,
    transcripts,
)
from .drive_stream import Node, head, require
from .drive_transport import listen, sync


class Service:
    def __init__(self, home):
        require(deck_history.owner(home))
        self.node = Node(home)
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.state = "idle"
        self.errors = set()
        self.collector = None
        self.capture_error = False
        self.worker = threading.Thread(target=self.run, daemon=True)
        self.worker.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.worker.join(timeout=6)

    def run(self):
        path = self.node.base / "poll.lock"
        with os.fdopen(
            os.open(path, os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR, 0o600), "r+b"
        ) as lock:
            while not self.stop.is_set():
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    self.state = "another local TAPE process is syncing"
                    self.stop.wait(3)
                    continue
                try:
                    self.poll()
                except Exception:  # noqa: BLE001 - errors must not disclose local data
                    self.state = "unavailable"
                    self.stop.wait(3)

    def collect_local(self):
        """Standalone setups have no paired LaunchAgent. Keep capture off the sync thread."""
        from .onboarding import refresh

        while not self.stop.is_set():
            try:
                with self.node.db() as db:
                    enabled = db.execute(
                        "SELECT 1 FROM streams WHERE active AND writable AND mode!='curated'"
                    ).fetchone()
                if enabled:
                    result = refresh(self.node.home, force=True)
                    self.capture_error = bool(result and result.get("errors"))
            except Exception:  # noqa: BLE001 - local capture cannot stop network updates
                self.capture_error = True
            self.stop.wait(15)

    def _exchange(self, profile, quic, listening):
        stream, host, transport, started = profile
        node = self.node
        if self.stop.is_set():
            return True
        try:
            with node.db() as db:
                require(node.profile(db, stream)["started"] == started)
            drive_activity.collect(node, stream)
            if self.stop.is_set():
                return True
            if transport == "iroh":
                require(quic)
                if host != node.device:
                    quic(stream, host)
            elif host != node.device:
                sync(node, stream, rounds=4)
            else:
                require(listening)
        except Exception:  # noqa: BLE001 - never share remote messages or local paths
            self.errors.add(stream)
            with node.db(True) as db:
                db.execute(
                    "UPDATE streams SET status='retrying' WHERE id=? AND active=1 AND started=?",
                    (stream, started),
                )
            return False
        self.errors.discard(stream)
        if host == node.device:
            with node.db(True) as db:
                db.execute(
                    "UPDATE streams SET status='listening' WHERE id=? AND active=1 AND started=? AND status!='listening'",
                    (stream, started),
                )
        return True

    def poll(self):
        node = self.node
        if node.home.name == "tape-local" and self.collector is None:
            self.collector = threading.Thread(target=self.collect_local, daemon=True)
            self.collector.start()
        with ExitStack() as stack:
            bound = None
            tasks = {}
            retries = {}
            pool = None
            while not self.stop.is_set():
                with node.db() as db:
                    profiles = db.execute(
                        "SELECT id,host,endpoint,started FROM streams WHERE active=1"
                    ).fetchall()
                hosts = {p["endpoint"] for p in profiles if p["host"] == node.device}
                require(len(hosts) <= 1)
                endpoint = next(iter(hosts), None)
                needs_iroh = any(p["endpoint"] == "iroh" for p in profiles)
                now = time.monotonic()
                for key, task in list(tasks.items()):
                    if task.done():
                        del tasks[key]
                        if task.result():
                            retries.pop(key, None)
                        else:
                            delay = min(60, 2 * retries.get(key, (1.5, 0))[0])
                            retries[key] = (delay, now + delay)
                active = {(r["id"], r["started"]) for r in profiles}
                retries = {k: v for k, v in retries.items() if k in active}
                if bound != (endpoint, needs_iroh):
                    # Drain the old pool before its transport closes. This also
                    # prevents two workers from racing a single stream cursor.
                    stack.close()
                    tasks.clear()
                    quic = None
                    listening = False
                    if endpoint and endpoint != "iroh":
                        try:
                            stack.enter_context(listen(node, endpoint))
                            listening = True
                        except OSError:
                            pass  # Incoming bind failure must not stop outgoing subscriptions.
                    if needs_iroh:
                        try:
                            from .drive_iroh import network

                            quic = stack.enter_context(
                                network(node, endpoint == "iroh")
                            )
                            if endpoint == "iroh":
                                listening = True
                        except Exception:  # noqa: BLE001 - keep private TLS streams running
                            quic = None
                    pool = stack.enter_context(
                        ThreadPoolExecutor(max_workers=6, thread_name_prefix="drive")
                    )
                    ready = (not endpoint or listening) and (not needs_iroh or quic)
                    bound = (endpoint, needs_iroh) if ready else None
                self.state = (
                    "listening"
                    if listening
                    else ("unavailable" if endpoint else "ready")
                )
                for profile in profiles:
                    key = (profile["id"], profile["started"])
                    if self.stop.is_set():
                        break
                    if key not in tasks and retries.get(key, (0, 0))[1] <= now:
                        tasks[key] = pool.submit(
                            self._exchange, profile, quic, listening
                        )
                self.wake.wait(3)
                self.wake.clear()

    def overview(self):
        node = self.node
        streams = []
        with node.db() as db:
            for p in db.execute("SELECT * FROM streams WHERE active=1"):
                sid = p["id"]
                hosted = p["host"] == node.device
                row = {
                    k: p[k]
                    for k in (
                        "scope",
                        "id",
                        "mode",
                        "label",
                        "writable",
                        "endpoint",
                        "host",
                        "last_ok",
                    )
                }
                row.update(
                    hosted=hosted,
                    status=self.state if hosted else p["status"],
                    count=head(db, sid)[0],
                    pending=db.execute(
                        "SELECT count(*) FROM queue WHERE stream=?", (sid,)
                    ).fetchone()[0],
                    requests=[
                        dict(r)
                        for r in db.execute(
                            "SELECT id,device,expires FROM joins WHERE stream=? AND approved=0 AND expires>?",
                            (sid, time.time()),
                        )
                    ],
                    members=[
                        dict(m)
                        for m in db.execute(
                            "SELECT device,writable FROM members WHERE stream=? AND active=1",
                            (sid,),
                        )
                    ],
                )
                if self.capture_error and p["writable"] and p["mode"] != "curated":
                    row["status"] = "local capture needs attention"
                if sid in self.errors or p["status"] == "retrying":
                    row["status"] = "retrying · check network, access and folder"
                streams.append(row)
        return {
            "iroh": importlib.util.find_spec("iroh") is not None,
            "agent_sync": drive_background.enabled(node.home),
            "contact": node.contact,
            "device": node.device,
            "streams": streams,
            "projects": sorted(catalog.projects(node.home)),
            "full": transcripts.enabled(node.home),
        }

    def handle(self, req):
        node = self.node
        require(deck_history.owner(node.home))
        action = req["action"]
        if action == "overview":
            return self.overview()
        if action == "inspect":
            return node.inspect(req["invite"])
        if action == "activity":
            return drive_activity.timeline(
                node, req["stream"], after=req.get("after", 0), limit=10
            )
        require(req.get("consent") is True)
        result = {}
        if req.get("endpoint") == "iroh" or action == "claim":
            require(req.get("public_discovery") is True)
            from . import drive_iroh
        if action == "link":
            result["code"] = drive_links.issue(node, req["stream"])
        elif action == "decide":
            drive_links.decide(
                node,
                req["stream"],
                req["id"],
                req["device"],
                req["approve"],
                req.get("collaborate", False),
            )
        elif action == "claim":
            publisher, token = drive_links.parse(req["code"])
            require(publisher == req["publisher"] and publisher != node.device)
            result = asyncio.run(drive_iroh.request_access(node, publisher, token))
        elif action == "agent_sync":
            drive_background.configure(node.home, req["enabled"])
        elif action == "create":
            require(
                req["endpoint"]
                and (req["mode"] != "conversation" or transcripts.enabled(node.home))
            )
            result["stream"] = node.create(
                req["scope"],
                req["label"],
                req["mode"],
                endpoint=req["endpoint"],
                consent=True,
            )
        elif action == "invite":
            result["invite"] = node.invite(
                req["stream"],
                req["contact"],
                collaborate=req["collaborate"],
                consent=True,
            )
        elif action == "subscribe":
            invite = node.inspect(req["invite"])
            require(
                not req["contribute"]
                or invite["mode"] != "conversation"
                or transcripts.enabled(node.home)
            )
            result["stream"] = node.subscribe(
                req["scope"],
                req["invite"],
                req["endpoint"],
                publisher=req["publisher"],
                consent=True,
                contribute=req["contribute"],
            )
        elif action == "leave":
            node.leave(req["stream"])
        elif action == "revoke":
            node.revoke(req["stream"], req["device"])
        elif action == "publish":
            text = req["text"].strip()
            require(0 < len(text) <= 1000 and text == transcripts.redact(text))
            basis = req.get("basis", "statement")
            require(basis in drive_activity.FINDING_TYPES)
            conditions = {"basis": basis}
            for field in ("environment", "revision"):
                value = req.get(field, "")
                require(isinstance(value, str))
                if value.strip():
                    conditions[field] = value.strip()
            result["event"] = node.publish(
                req["stream"],
                kind="finding",
                source=secrets.token_hex(32),
                observed=time.time(),
                agent="owner",
                text=text,
                conditions=conditions,
                supersedes=req.get("supersedes"),
            )
        else:
            raise ValueError
        self.wake.set()
        return result
