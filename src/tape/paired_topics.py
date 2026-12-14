"""One-hop, explicitly addressed copies of approved project topics."""

import fcntl
import math
import os
import re
import secrets
import time

from . import catalog
from .local_history import SUBJECT, excerpt
from .peer import digest
from .personal import _identity


def bindings(home, machine, projects):
    """Bind a project to this installation and path without sending the path."""
    key = home / "pair-key"
    if key.is_symlink():
        raise ValueError
    with key.open("a+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        os.fchmod(stream.fileno(), 0o600)
        stream.seek(0)
        salt = stream.read()
        if not salt:
            salt = secrets.token_hex(32)
            stream.write(salt)
    return {s: digest([salt, machine, s, p]) for s, p in projects.items()}


def destination(home, scope):
    from .machines import peer

    snapshot = peer(home)
    binding = snapshot.get("bindings", {}).get(scope)
    if binding:
        return {"machine": snapshot["machine"], "binding": binding}
    return None


def _hex(value):
    return isinstance(value, str) and bool(re.fullmatch("[a-f0-9]{64}", value))


def _validate(topic, record):
    from .approved import _topic, report_questions, topic_phrases

    if (
        _topic(topic) != topic
        or not isinstance(record, dict)
        or set(record)
        - {
            "context",
            "recording",
            "commit_report",
            "report_questions",
            "prompt_phrases",
        }
        != {"statements", "automatic"}
        or type(record["automatic"]) is not bool
        or (
            "prompt_phrases" in record
            and (
                not record["automatic"]
                or record["prompt_phrases"] != topic_phrases(topic)
            )
        )
    ):
        raise ValueError
    rows = record["statements"]
    if not isinstance(rows, list) or not rows:
        raise ValueError
    if "context" in record:
        if len(rows) != 1:
            raise ValueError
        rows = [record["context"], *rows]
    last = {}
    for s in rows:
        if not isinstance(s, dict) or set(s) != {
            "session",
            "line",
            "agent",
            "quote",
            "timestamp",
        }:
            raise ValueError
        if (
            s["agent"] not in ("codex", "claude", "opencode", "antigravity")
            or not _hex(s["session"])
            or type(s["line"]) is not int
            or not 0 < s["line"] < 2**53
            or type(s["timestamp"]) not in (int, float)
            or not math.isfinite(s["timestamp"])
            or not 0 <= s["timestamp"] < 253402300800
            or not isinstance(s["quote"], str)
            or not s["quote"].strip()
            or not excerpt(
                {"subject": SUBJECT, "source": {}, "state": {"text": s["quote"]}}, True
            )
        ):
            raise ValueError
        source = (s["agent"], s["session"])
        if s["line"] <= last.get(source, 0):
            raise ValueError
        last[source] = s["line"]
    multiple = len(last) > 1
    if "commit_report" in record:
        from .commit_context import validate_report

        if len(record["statements"]) != 1 or "recording" in record:
            raise ValueError
        validate_report(record["commit_report"], record["statements"][0])
    if "report_questions" in record and (
        not record["automatic"]
        or "commit_report" not in record
        or record["report_questions"]
        != report_questions(record["commit_report"]["prefix"])
    ):
        raise ValueError("Invalid revision questions")
    if "recording" in record:
        from .camera_followup import validate_recording

        if len(record["statements"]) != 1:
            raise ValueError
        validate_recording(record["recording"], record["statements"][0])
    if "context" in record:
        if multiple or not 0 <= rows[1]["timestamp"] - rows[0]["timestamp"] <= 900:
            raise ValueError("Invalid earlier context")
    elif multiple or len(rows) > 3:
        from .corrections import explicit_history

        if not explicit_history(rows):
            raise ValueError("Unrelated session sources")


def outgoing(home, machine, projects):
    from .approved import _read
    from .corrections import holds, latest_hold
    from .machines import pairing, peer

    if not (home / "pair.json").exists():
        return {}
    address = bindings(home, machine, projects)
    packet = {"bindings": address, "shared": {}, "generated_ns": time.time_ns()}
    if (home / "approved").is_symlink() or not (home / "approved").is_dir():
        return packet
    paused = holds(home)
    target = pairing(home)["peer"]
    remote = peer(home).get("bindings", {})
    for scope, path in projects.items():
        if scope not in remote:
            continue
        dest = {"machine": target, "binding": remote[scope]}
        for topic, record in _read(
            home / "approved" / (digest([scope, path]) + ".cart")
        ).items():
            if record.get("destination") != dest or latest_hold(
                paused, scope, path, record
            ):
                continue
            item = {
                k: record[k]
                for k in (
                    "statements",
                    "automatic",
                    "context",
                    "recording",
                    "commit_report",
                    "report_questions",
                    "prompt_phrases",
                )
                if k in record
            }
            _validate(topic, item)
            packet["shared"].setdefault(scope, {"destination": dest, "topics": {}})[
                "topics"
            ][topic] = item
    return packet


def incoming(home, machine, data):
    if not any(k in data for k in ("bindings", "shared", "generated_ns")):
        return {}
    address = data.get("bindings")
    shared = data.get("shared")
    stamp = data.get("generated_ns")
    if (
        type(stamp) is not int
        or not 0 < stamp < 2**63
        or not isinstance(address, dict)
        or address.keys() != data["reports"].keys()
        or not all(_hex(x) for x in address.values())
        or not isinstance(shared, dict)
        or not shared.keys() <= address.keys()
    ):
        raise ValueError
    local = bindings(home, machine, catalog.projects(home)) if shared else {}
    received = {}
    for scope, bundle in shared.items():
        if (
            not isinstance(bundle, dict)
            or set(bundle) != {"destination", "topics"}
            or not isinstance(bundle["topics"], dict)
        ):
            raise ValueError
        for topic, record in bundle["topics"].items():
            _validate(topic, record)
        if scope in local and bundle["destination"] == {
            "machine": machine,
            "binding": local[scope],
        }:
            received[scope] = bundle
    return {"bindings": address, "shared": received, "generated_ns": stamp}


def received(home, scope):
    from .machines import peer

    snapshot = peer(home, include_shared=True)
    bundle = snapshot.get("shared", {}).get(scope)
    if not bundle:
        return {}, None, None
    machine = _identity((home / "machine").read_text().strip())
    binding = bindings(home, machine, {scope: catalog.projects(home)[scope]})[scope]
    if bundle["destination"] != {"machine": machine, "binding": binding}:
        return {}, None, None
    return bundle["topics"], snapshot["machine"], snapshot["time"]


def store(home, data):
    """Serialize delivery and never let delayed snapshots undo a withdrawal."""
    from .machines import peer
    from .studio import atomic

    with (home / ".snapshot.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = peer(home)
        if previous.get("generated_ns", 0) and previous["generated_ns"] >= data.get(
            "generated_ns", 0
        ):
            raise ValueError("Stale peer snapshot")
        atomic(home / "peer.json", data)
