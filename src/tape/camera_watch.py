"""Private capture inventory. Only reviewed sources are eligible for agent recall."""

import json
import sqlite3
import time
from pathlib import Path

from . import bench_evidence, camera, catalog, transition
from .peer import digest
from .recorder import session

ERRORS = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    RuntimeError,
    sqlite3.Error,
)


def folders(home):
    path = home / "camera-watch.json"
    if not path.is_file() or path.is_symlink():
        return {}
    mapping = json.loads(path.read_bytes())
    if not isinstance(mapping, dict):
        raise TypeError
    return mapping


def _binding(home, scope):
    project = catalog.projects(home)[scope]
    cfg = folders(home)[scope]
    if cfg["workspace"] != project:
        raise ValueError("Project changed")
    root = Path(cfg["directory"])
    if not root.is_absolute() or root.resolve() != root:
        raise ValueError("Use an absolute directory without symlinks")
    return root, digest([scope, project, str(root)])


def _reviewed(home, scope):
    cfg = home / "bench.json"
    if (
        cfg.is_file()
        and not cfg.is_symlink()
        and catalog.projects(home)[scope] in json.loads(cfg.read_bytes())["workspaces"]
    ):
        return bench_evidence.load(home)
    return {"aliases": {}, "sources": {}}


def _stamp(path):
    def info(p):
        s = p.lstat()
        return (p.name, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)

    folder = path.with_suffix("")
    if path.is_symlink() or folder.is_symlink() or not folder.is_dir():
        raise ValueError
    return digest(
        [info(path), info(folder), [info(f) for f in sorted(folder.glob("*.jpg"))]]
    )


def _latest(tape):
    latest = {}
    for i in range(len(tape) - 1, -1, -1):
        row = tape[i][0]
        latest.setdefault(row["slot"], row)
    return latest


def poll(home, scope):
    root, key = _binding(home, scope)
    if not root.is_dir():
        raise ValueError("Recording directory offline")
    data = _reviewed(home, scope)
    builds = [v["build"] for v in data["sources"].values() if "build" in v]
    policy = digest([data["aliases"], builds])
    profile = transition.profile(home, root)
    stats = {"added": 0, "changed": 0, "unavailable": 0, "cached": 0, "skipped": 0}
    with session(home / "camera-history", key) as writer:
        tape = writer.memory
        previous = _latest(tape)
        pending = []

        def add(slot, status, stamp=None, record=None):
            stats[status] += 1
            pending.append(
                (
                    "camera",
                    {
                        "slot": slot,
                        "status": status,
                        "observed": time.time(),
                        "stamp": stamp,
                        "record": record,
                    },
                    None,
                    record is not None,
                )
            )

        for path in sorted(root.iterdir()):
            if path.suffix != ".json":
                continue
            slot = digest([key, path.name])
            prior = previous.pop(slot, None)
            try:
                settings = profile if transition.selected(profile, path) else None
                key_policy = (
                    digest([policy, transition.METHOD, settings])
                    if settings
                    else policy
                )
                stamp = digest([key_policy, _stamp(path)])
                if prior and prior["stamp"] == stamp:
                    stats["cached"] += 1
                    continue
                record = camera.inspect(
                    path, data["aliases"], builds=builds, profile=settings
                )
                if digest([key_policy, _stamp(path)]) != stamp:
                    raise ValueError("Recording changed during scan")
            except ERRORS:
                if prior and prior["record"] is not None:
                    add(slot, "unavailable")
                else:
                    stats["skipped"] += 1
                continue
            add(slot, "changed" if prior else "added", stamp, record)
        for slot, prior in previous.items():
            if prior["record"] is not None:
                add(slot, "unavailable")
        if not root.is_dir() or root.resolve() != root:
            raise ValueError("Recording directory offline")
        for start in range(0, len(pending), 64):
            tape.record_many(pending[start : start + 64])
    return stats


def refresh(home):
    try:
        scopes = folders(home)
    except ERRORS:
        return {"errors": 1}
    result = {"errors": 0, "projects": {}}
    for scope in scopes:
        try:
            result["projects"][scope] = poll(home, scope)
        except ERRORS:
            result["errors"] += 1
    return result


def browse(home, scope, offset=0, *, history=False):
    if (
        not isinstance(scope, str)
        or type(offset) is not int
        or offset < 0
        or type(history) is not bool
    ):
        raise ValueError
    root, key = _binding(home, scope)
    refs = _reviewed(home, scope)["sources"]
    sources = {
        r["sha256"]: name for name, r in refs.items() if "file" in r and "sha256" in r
    }
    frames = {
        r["sha256"]: name
        for name, r in refs.items()
        if "directory" in r and "sha256" in r
    }
    names = {
        digest([key, p.name]): p.name
        for p in root.glob("*.json")
        if p.name.isprintable()
    }
    with session(home / "camera-history", key) as reader:
        tape = reader.memory
        seen = set()
        rows = []
        total = 0
        pending = {}
        for i in range(len(tape) - 1, -1, -1):
            event = tape[i][0]
            slot = event["slot"]
            if slot in pending and event["record"]:
                newer = pending.pop(slot)
                current = newer["record"]
                before = event["record"]
                changes = [
                    k
                    for k in (
                        "sidecar_sha256",
                        "frames_sha256",
                        "serial_mentions",
                        "running_build",
                        "frames",
                        "span_ms",
                        "reported_total_ms",
                        "transition",
                    )
                    if current.get(k) != before.get(k)
                ]
                newer["previous"] = {
                    "turn": i,
                    "changed": changes,
                    "total_ms": before["reported_total_ms"],
                    "frames": before["frames"],
                }
            latest = slot not in seen
            seen.add(slot)
            if not history and (not latest or event["record"] is None):
                continue
            total += 1
            if not offset < total <= offset + 20:
                continue
            row = {**event, "turn": i, "latest": latest, "name": names.get(slot)}
            rec = event["record"]
            if rec:
                pending[slot] = row
                log = sources.get(rec["sidecar_sha256"])
                film = frames.get(rec["frames_sha256"])
                if (
                    log
                    and film
                    and refs[log]["file"] == refs[film]["directory"] + ".json"
                ):
                    row["reviewed_sources"] = [log, film]
            rows.append(row)
    return {"total": total, "rows": rows, "online": root.is_dir()}
