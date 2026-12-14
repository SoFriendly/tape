"""One-hop Personal history over an existing, owner-authenticated SSH pair."""

import base64
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import catalog
from . import transcripts as tr
from .personal import _identity

LIMIT = 96 * 1024 * 1024


def profile(user):
    base = user / ".local/share"
    desktop = base / "tape-studio"
    if (desktop / "pair.json").is_file() and (desktop / "run").is_file():
        if desktop.resolve() != desktop or desktop.stat().st_uid != os.getuid():
            raise ValueError("Unexpected desktop profile")
        return desktop
    return base / "tape-local"


def identity(home):
    pair = json.loads((home / "pair.json").read_bytes())
    local = _identity((home / "machine").read_text().strip())
    peer = _identity(pair["peer"])
    key = home / "pair-key"
    if local == peer or key.is_symlink() or not key.stat().st_size:
        raise ValueError("Invalid pair")
    return {
        "local": local,
        "peer": peer,
        "key": hashlib.sha256(key.read_bytes()).hexdigest(),
    }


def configure(home, selection):
    from .studio import atomic

    path = home / "owner-history.json"
    if selection == "off":
        path.unlink(missing_ok=True)
        return
    if not tr.enabled(home) or not selection:
        raise ValueError("Enable full history first")
    projects = catalog.projects(home)
    if selection != "all":
        if not set(selection) <= projects.keys():
            raise ValueError("Choose registered projects")
        selection = {k: projects[k] for k in sorted(selection)}
    atomic(path, dict(**identity(home), selection=selection))


def policy(home):
    path = home / "owner-history.json"
    if not path.is_file() or path.is_symlink() or not tr.enabled(home):
        return None
    if not (home / "pair.json").is_file():
        return None
    data = json.loads(path.read_bytes())
    if any(data.get(k) != v for k, v in identity(home).items()):
        return None
    projects = catalog.projects(home)
    if data["selection"] != "all" and not data["selection"].items() <= projects.items():
        return None
    return data


def mirror(home, config):
    fingerprint = hashlib.sha256(tr.encode(config)).hexdigest()
    return home / ("owner-" + fingerprint + ".cart")


def replica(home):
    config = policy(home)
    if config:
        path = mirror(home, config)
        if path.is_file() and not path.is_symlink():
            with tr.connect(path) as db:
                state = checkpoint(db)
            if state:
                current = catalog.projects(home)
                return (
                    path,
                    config["peer"],
                    {
                        k: v
                        for k, v in state["projects"].items()
                        if current.get(k) == state["local"][k]
                    },
                )
    return None


def checkpoint(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='progress'").fetchone():
        row = db.execute("SELECT data FROM progress").fetchone()
        if row:
            return json.loads(row[0])
    return {}


def send(out, obj):
    out.write(tr.encode(obj) + b"\n")


def read(stream):
    line = stream.readline(LIMIT + 1)
    if not line.endswith(b"\n") or len(line) > LIMIT:
        raise ValueError("Incomplete owner stream")
    return json.loads(line)


def transfer(source, out, cursor, folders, valid):
    with tr.connect(source) as db:
        start, checksum = cursor
        if start and db.execute(
            "SELECT sha256 FROM turns WHERE id=?", (start,)
        ).fetchone() != (checksum,):
            # SQLite can reuse the last ID when an in-progress turn changes.
            start = 0
        stop = db.execute("SELECT coalesce(max(id),0) FROM turns").fetchone()[0]
        last = cursor if start else [0, ""]
        while start < stop:
            if not valid():
                raise ValueError("Owner sync disabled")
            rows = db.execute(
                "SELECT * FROM turns WHERE id>? AND id<=? ORDER BY id LIMIT 128",
                (start, stop),
            ).fetchall()
            if not rows:
                break
            for row in rows:
                last = [row[0], row[5]]
                if folders is None or row[1] in folders:
                    send(out, [*row[:6], base64.b64encode(row[6]).decode()])
            start = last[0]
        send(out, {"end": last})
        out.flush()


def receive(stream, db, state, allowed, valid):
    total = 0
    batch = []
    size = 0
    while True:
        row = read(stream)
        end = isinstance(row, dict)
        if end:
            state["cursor"] = row["end"]
            state["completed"] = int(time.time())
        else:
            page = base64.b64decode(row[6], validate=True)
            if len(row) != 7 or type(row[0]) is not int or row[0] < 1:
                raise ValueError
            if allowed is not None and row[1] not in allowed:
                raise ValueError("Project outside owner grant")
            item = tr.checked((*row[:6], page))
            if hashlib.sha256(tr.encode(item)).hexdigest() != row[5]:
                raise ValueError("Unexpected page encoding")
            batch.append(item)
            size += len(page)
            state["cursor"] = [row[0], row[5]]
        if end or len(batch) >= 512 or size >= 4 * 1024 * 1024:
            if not valid():
                raise ValueError("Owner sync disabled")
            total += tr.append(db, batch)
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS progress(data TEXT)")
                db.execute("DELETE FROM progress")
                db.execute("INSERT INTO progress VALUES(?)", (json.dumps(state),))
            if end:
                return total
            batch.clear()
            size = 0


def session(home, source, stream, out, *, initiator):
    config = policy(home)
    if not config:
        raise ValueError("Enable conversation sync on both paired computers")
    with (home / ".owner-sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tr.connect(mirror(home, config), write=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            old = checkpoint(db)
            projects = (
                catalog.projects(home)
                if config["selection"] == "all"
                else config["selection"]
            )
            hello = {
                "version": 1,
                "name": config["local"],
                "target": config["peer"],
                "key": config["key"],
                "projects": projects,
                "all": config["selection"] == "all",
                "cursor": old.get("cursor", [0, ""]),
            }
            if initiator:
                send(out, hello)
                out.flush()
            other = read(stream)
            if (
                other["version"] != 1
                or other["target"] != config["local"]
                or other["name"] != config["peer"]
                or other["key"] != old.get("key", other["key"])
            ):
                raise ValueError("Owner pair changed")
            if hello["all"] != other["all"] or (
                not hello["all"] and projects.keys() != other["projects"].keys()
            ):
                raise ValueError(
                    "Select the same sharing mode and labels on both computers"
                )
            if not initiator:
                send(out, hello)
                out.flush()
            both = hello["all"] and other["all"]
            common = projects.keys() & other["projects"].keys()
            remote = {k: other["projects"][k] for k in common}
            if not both and not common:
                raise ValueError("No shared project labels")
            state = {
                "key": other["key"],
                "projects": remote,
                "local": {k: projects[k] for k in common},
            }

            def valid():
                return policy(home) == config

            def push():
                if not valid():
                    raise ValueError("Owner sync disabled")
                transfer(
                    source,
                    out,
                    other["cursor"],
                    None if both else {projects[k] for k in common},
                    valid,
                )

            if initiator:
                push()
            count = receive(
                stream, db, state, None if both else set(remote.values()), valid
            )
            if not initiator:
                push()
            return count


def endpoint(home):
    try:
        if not policy(home):
            raise ValueError
        user = Path.home().resolve()
        tr.scan(user, catalog.projects(home), all_history=True)
        session(
            home,
            tr.archive_path(user),
            sys.stdin.buffer,
            sys.stdout.buffer,
            initiator=False,
        )
    except Exception:  # noqa: BLE001 - Never echo transcript data into SSH logs.
        raise SystemExit(
            "Owner history unavailable. Check pairing and consent on both computers."
        ) from None


def sync(home):
    if not policy(home):
        return
    pair = json.loads((home / "pair.json").read_bytes())
    alias = _identity(pair["ssh"])
    if home.name not in ("tape-local", "tape-studio"):
        raise ValueError
    cmd = [
        "/usr/bin/ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        alias,
        f'exec "$HOME/.local/share/{home.name}/run" history',
    ]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            n = session(
                home,
                tr.archive_path(Path.home().resolve()),
                proc.stdout,
                proc.stdin,
                initiator=True,
            )
            proc.stdin.close()
            if proc.wait(timeout=30):
                raise ValueError("Owner exchange failed")
            return n
        finally:
            if proc.poll() is None:
                proc.kill()


def confirm(home, selection):
    target = identity(home)["peer"]
    print(
        f"Exchange existing and future raw conversations with {target} over SSH ({selection}). Includes tool output and possible secrets. Both computers store unencrypted copies. Authorized clients may send retrieved text to providers."
    )
    return sys.stdin.isatty() and input(
        "Approve on this computer? [y/N] "
    ).strip().lower() in ("yes", "y")


def describe(home):
    if not (home / "pair.json").is_file():
        return "No paired computer. Run tape pair SSH_ALIAS first."
    cfg = policy(home)
    peer = identity(home)["peer"]
    mode = (
        "off"
        if not cfg
        else "all"
        if cfg["selection"] == "all"
        else ", ".join(cfg["selection"])
    )
    result = f"Paired with {peer}. Conversation sync on this computer: {mode}."
    if cfg:
        copy = replica(home)
        if copy:
            with tr.connect(copy[0]) as db:
                total = db.execute("SELECT count(*) FROM turns").fetchone()[0]
                updated = checkpoint(db).get("completed")
            result += f" Received {total:,} turns."
            if updated:
                result += time.strftime(
                    " Last received %Y-%m-%d %H:%M:%S.", time.localtime(updated)
                )
        else:
            result += " Waiting for the first exchange."
        result += " Use tape sync --history off to stop."
    else:
        result += " For conversations, run tape sync --history all or tape sync --project LABEL on both."
    if home.name == "tape-local":
        result += " Run tape sync --watch on the initiating computer."
    return result


def query(home, db, projects, fn, params, raw):
    """Use the client's existing project grants. The peer always stays masked."""
    copy = replica(home)
    paths = {} if not copy else {k: v for k, v in copy[2].items() if k in projects}
    scope = params.get("scope")
    if not paths or (scope not in paths and not params.get("cross_project")):
        return fn(db, projects, **params, raw=raw)
    local = (home / "machine").read_text().strip()
    with tr.connect(copy[0]) as other:
        other.execute("BEGIN")
        sources = [(db, projects, raw, local), (other, paths, False, copy[1])]
        if fn is tr.search:
            offset = params.get("offset", 0)
            limit = params.get("limit", 8)
            ranks = []
            for i, (conn, mapping, plain, name) in enumerate(sources):
                values = tr.search(conn, mapping, **params, raw=plain, _ranking=True)
                ranks.extend((v[0], i, pos) for pos, v in enumerate(values))
            ranks.sort()
            page = ranks[offset : offset + limit]
            hits = {}
            for i, (conn, mapping, plain, name) in enumerate(sources):
                selected = [pos for _, index, pos in page if index == i]
                if selected:
                    opts = dict(params, offset=selected[0], limit=len(selected))
                    for pos, hit in zip(
                        selected,
                        tr.search(conn, mapping, **opts, raw=plain)["hits"],
                        strict=True,
                    ):
                        hits[i, pos] = dict(hit, machine=name, redaction=not plain)
            return {
                "hits": [hits[i, pos] for _, i, pos in page],
                "redaction": not raw,
                "next_offset": offset + limit if len(ranks) > offset + limit else None,
            }
        if fn is tr.seek and not params.get("page_id"):
            n = params.get("occurrence", -1)
            if type(n) is not int or not 1 <= abs(n) <= 10001:
                raise ValueError
            opts = {
                k: v
                for k, v in params.items()
                if k in ("query", "scope", "role", "agent", "since", "as_of")
            }
            opts.update(
                order="latest" if n < 0 else "earliest", limit=1, offset=abs(n) - 1
            )
            hits = query(home, db, projects, tr.search, opts, raw)["hits"]
            if not hits:
                return {
                    "anchor": None,
                    "before": None,
                    "after": None,
                    "redaction": not raw,
                }
            params = dict(
                params,
                page_id=hits[0]["page_id"],
                query="",
                agent="",
                role="",
                occurrence=-1,
            )
        for conn, mapping, plain, name in sources:
            if conn.execute(
                "SELECT 1 FROM turns WHERE project=? AND sha256=?",
                (mapping[scope], params["page_id"]),
            ).fetchone():
                return dict(fn(conn, mapping, **params, raw=plain), machine=name)
        raise ValueError("No authorized turn")


def aliases(user):
    """Suggest literal owner-configured SSH aliases without probing the network."""
    import re

    path = user / ".ssh/config"
    if path.is_symlink() or not path.is_file():
        return []
    result = set()
    for line in path.read_text(errors="replace").splitlines():
        words = line.partition("#")[0].split()
        if words and words[0].lower() == "host":
            result.update(
                w
                for w in words[1:]
                if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", w)
            )
    return sorted(result)[:20]
