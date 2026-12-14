"""Two Mac exchange. Structured reports and separately approved project topics."""

import json
import subprocess
import time
from hashlib import sha256

from . import catalog, paired_topics
from .deck import timeline
from .peer import identity
from .personal import Personal, _identity


def pairing(home):
    config = json.loads((home / "pair.json").read_text())
    _identity(config["peer"])
    return config


RUNNERS = ("pytest", "unittest", "platformio")


def validate(row):
    identity(row)
    state = row["state"]
    if row["subject"] not in RUNNERS or state.get("result") not in ("passed", "failed"):
        raise ValueError
    for k, v in state.items():
        if k == "result" or (k == "self_reported" and v is True):
            continue
        if k not in ("tests", "passed") or type(v) is not int or not 0 <= v <= 99999999:
            raise ValueError("Only numeric runner summaries can be exchanged")
    return row


def local_rows(home, scope):
    _identity(scope)
    person = Personal(home / "reports", scope)
    path = person.root / (sha256(person.timeline.encode()).hexdigest() + ".cart")
    if not path.is_file() or path.is_symlink():
        return []
    return [validate(row) for row in timeline(path)]


def status(value):
    if value is None:
        return None
    if not isinstance(value, dict) or any(
        type(value.get(k)) is not int or value[k] < 0 for k in ("updated", "errors")
    ):
        raise ValueError("Invalid capture status")
    return {k: value[k] for k in ("updated", "errors")}


def last_capture(home):
    path = home / "capture.json"
    return status(json.loads(path.read_bytes())) if path.is_file() else None


def packet(home, machine, *, scopes=None):
    projects = catalog.projects(home)
    revisions = catalog.catalog(home)
    if scopes is not None:
        projects = {scope: projects[scope] for scope in scopes}
        revisions = {scope: revisions.get(scope) for scope in scopes}
    return {
        **paired_topics.outgoing(home, machine, projects),
        "machine": machine,
        "capture": last_capture(home),
        "catalog": revisions,
        "time": int(time.time()),
        "reports": {scope: local_rows(home, scope) for scope in projects},
    }


def accept(home, machine, raw):

    if not raw or len(raw) > 16 * 1024 * 1024:
        raise ValueError
    data = json.loads(raw)
    expected = pairing(home)["peer"]
    if (
        expected == machine
        or data["machine"] != expected
        or type(data["time"]) is not int
    ):
        raise ValueError
    if not isinstance(data["reports"], dict) or len(data["reports"]) > 4096:
        raise ValueError
    reports = {
        _identity(scope): [validate(row) for row in rows]
        for scope, rows in data["reports"].items()
    }
    paired_topics.store(
        home,
        {
            **paired_topics.incoming(home, machine, data),
            "machine": expected,
            "time": data["time"],
            "capture": status(data.get("capture")),
            "reports": reports,
            "catalog": catalog.validate_catalog(data.get("catalog", {})),
        },
    )
    return {scope: len(rows) for scope, rows in reports.items()}


def exchange(home):
    machine = _identity((home / "machine").read_text().strip())
    alias = _identity(pairing(home)["ssh"])
    data = json.dumps(packet(home, machine)).encode()
    reply = subprocess.run(
        [
            "/usr/bin/ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=8",
            alias,
            'exec "$HOME/.local/share/tape-studio/run" exchange',
        ],
        input=data,
        capture_output=True,
        check=True,
        timeout=40,
    )
    return accept(home, machine, reply.stdout)


def peer(home, *, include_shared=False):
    path = home / "peer.json"
    if not path.is_file():
        return {"reports": {}, "time": None, "machine": None}
    saved = json.loads(path.read_bytes())
    if not (home / "pair.json").exists() or saved["machine"] != pairing(home)["peer"]:
        return {"reports": {}, "time": None, "machine": None}
    if not include_shared:
        saved.pop("shared", None)
    return saved


class MachineTimeline:
    def __init__(self, home, machine, scope, remote, revisions):
        self.home = home
        self.machine = machine
        self.project = scope
        self.scope = f"{machine} / {scope}"
        self.remote = remote
        self.revisions = revisions
        self.checked_at = None
        self.errors = None

    def rows(self):
        if self.remote:
            saved = self.remote
            capture = saved.get("capture") or {}
            self.checked_at = capture.get("updated")
            self.errors = capture.get("errors")
            return saved["reports"].get(self.project, [])
        capture = last_capture(self.home) or {}
        self.checked_at = capture.get("updated")
        self.errors = capture.get("errors")
        return local_rows(self.home, self.project)


class MachineViews:
    """Reopen the latest registry and peer snapshot once per Deck request."""

    def __init__(self, home, machine):
        self.home = home
        self.machine = machine

    def __iter__(self):
        saved = peer(self.home)
        for origin, projects, revisions in [
            (self.machine, catalog.projects(self.home), catalog.catalog(self.home)),
            (saved["machine"], saved["reports"], saved.get("catalog", {})),
        ]:
            for scope in sorted(projects):
                yield MachineTimeline(
                    self.home,
                    origin,
                    scope,
                    saved if origin != self.machine else None,
                    revisions.get(scope),
                )


def views(home, machine):
    return MachineViews(home, machine)
