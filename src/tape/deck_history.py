"""Private Deck views. No file names, SQL, or access policy supplied by the browser."""

import json
import re
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from . import catalog, drive_projects, owner_sync
from . import transcripts as tr
from .peer import digest


def owner(home):
    base = Path.home().resolve() / ".local/share"
    return (
        home in (base / "tape-local", base / "tape-studio")
        and home.resolve() == home
        and (home / "personal.json").is_file()
        and not (home / "personal.json").is_symlink()
    )


def settings(home):
    path = home / "setup.json"
    return json.loads(path.read_bytes()) if path.is_file() else {"mode": "personal"}


def _projects(db, home):
    names = {folder: k for k, folder in catalog.projects(home).items()}
    paths = [r[0] for r in db.execute("SELECT DISTINCT project FROM turns")]
    labels = {
        p: names.get(p) or (Path(p).name if p else "Unassigned") or "Root"
        for p in paths
    }
    labels = {p: tr.redact(label)[:100] for p, label in labels.items()}
    used = Counter(labels.values())
    for p, label in labels.items():
        if p and p not in names and used[label] > 1:
            parent = Path(p).parent
            if parent.is_relative_to(Path.home()):
                parent = Path("~") / parent.relative_to(Path.home())
            labels[p] = f"{label} · {tr.redact(str(parent))}"
    # Even masked or truncated paths must remain distinguishable.
    used = Counter(labels.values())
    return {
        p: {
            "id": digest(["folder", p]),
            "name": label + (" · " + digest(p)[:6] if used[label] > 1 else ""),
            "scope": names.get(p),
            "exportable": bool(p),
        }
        for p, label in labels.items()
    }


def _hit(db, checksum):
    if not isinstance(checksum, str) or not re.fullmatch("[a-f0-9]{64}", checksum):
        raise ValueError
    return tr.checked(
        db.execute(
            "SELECT * FROM turns INDEXED BY pages WHERE sha256=?", (checksum,)
        ).fetchone()
    )


def _matches(db, projects, agent="", folder="", query="", offset=0):
    if (
        type(offset) is not int
        or offset < 0
        or not all(isinstance(s, str) and len(s) <= 256 for s in [agent, folder, query])
    ):
        raise ValueError
    query = query.strip()
    args = []
    filters = []
    if agent:
        filters.append("t.agent=?")
        args.append(agent)
    if folder:
        match = next((p for p, v in projects.items() if v["id"] == folder), None)
        if match is None:
            raise ValueError
        filters.append("t.project=?")
        args.append(match)
    join = ""
    if query:
        join = "JOIN search ON search.rowid=t.id"
        filters.append("search MATCH ?")
        args.append('text : "' + query.replace('"', '""') + '"')
    where = " AND ".join(filters) or "1"
    return db.execute(
        f"""SELECT t.project,t.agent,t.session_id,max(d.observed),count(*),
        min(CASE WHEN d.role='user' THEN t.turn_index END),min(t.turn_index)
        FROM turns t JOIN turn_times d ON t.id=d.turn_id {join} WHERE {where}
        GROUP BY t.project,t.agent,t.session_id
        ORDER BY max(d.observed) DESC,t.agent,t.session_id,t.project LIMIT ?""",
        (*args, offset + 21),
    ).fetchall()


def _sessions(sources, agent="", folder="", query="", offset=0):
    if type(offset) != int or offset < 0:
        raise ValueError
    rows = []
    for machine, (db, projects, remote) in sources.items():
        if folder and not any(v["id"] == folder for v in projects.values()):
            continue
        rows.extend(
            (machine, r) for r in _matches(db, projects, agent, folder, query, offset)
        )
    rows.sort(
        key=lambda pair: pair[1][3] if pair[1][3] is not None else float("-inf"),
        reverse=True,
    )
    results = []
    for machine, (root, provider, session, stamp, n, first, fallback) in rows[
        offset : offset + 20
    ]:
        db, projects, remote = sources[machine]
        row = db.execute(
            "SELECT * FROM turns WHERE project=? AND agent=? AND session_id=? AND turn_index=?",
            (root, provider, session, first if first is not None else fallback),
        ).fetchone()
        item = tr.checked(row)
        text = tr.redact(item["text"])
        start = max(0, text.casefold().find(query.casefold()) - 50)
        results.append(
            {
                "page": row[5],
                "machine": machine,
                "remote": remote,
                "conversation": digest([root, provider, session]),
                "agent": provider,
                "project": projects[root],
                "time": stamp,
                "count": n,
                "title": " ".join(text[start : start + 180].split()),
            }
        )
    return {"items": results, "more": len(rows) > offset + 20}


def _conversation(db, page, *, direction="around"):
    item = _hit(db, page)
    key = (item["project"], item["agent"], item["session_id"])

    def pages(op, order, n):
        return db.execute(
            f"""SELECT sha256,turn_index FROM turns
             WHERE project=? AND agent=? AND session_id=? AND turn_index {op} ?
             ORDER BY turn_index {order} LIMIT ?""",
            (*key, item["turn_index"], n),
        ).fetchall()

    if direction == "around":
        previous = pages("<", "DESC", 5)
        following = pages(">=", "ASC", 13)
        selected = previous[:4][::-1] + following[:12]
        older, newer = len(previous) > 4, len(following) > 12
    elif direction == "older":
        batch = pages("<", "DESC", 17)
        selected, older, newer = batch[:16][::-1], len(batch) > 16, True
    elif direction == "newer":
        batch = pages(">", "ASC", 17)
        selected, older, newer = batch[:16], True, len(batch) > 16
    elif direction == "latest":
        batch = db.execute(
            "SELECT sha256,turn_index FROM turns WHERE project=? AND agent=? AND session_id=? ORDER BY turn_index DESC LIMIT 17",
            key,
        ).fetchall()
        selected, older, newer = batch[:16][::-1], len(batch) > 16, False
    else:
        raise ValueError
    turns = []
    for checksum, _ in selected:
        row = tr.page_read(db, {"local": key[0]}, "local", checksum, max_chars=1800)
        turns.append(row)
    return {"items": turns, "older": older, "newer": newer}


def browse(home, request):
    if not owner(home) or not tr.enabled(home) or not isinstance(request, dict):
        raise ValueError
    request = request.copy()
    action = request.pop("action")
    if action == "refresh":
        from .onboarding import refresh

        refresh(home, force=True)
        action = "overview"
    local = (
        (home / "machine").read_text().strip()
        if (home / "machine").exists()
        else "Local"
    )
    copies = {local: tr.archive_path(Path.home().resolve())}
    replica = owner_sync.replica(home)
    if replica:
        copies[replica[1]] = replica[0]
    machine = request.pop("machine", "")
    if machine and machine not in copies:
        raise ValueError
    if action in ("conversation", "more"):
        with tr.connect(copies[machine or local]) as db:
            db.execute("BEGIN")
            if action == "conversation":
                return _conversation(db, **request)
            if set(request) != {"page", "offset"}:
                raise ValueError
            item = _hit(db, request["page"])
            return tr.page_read(
                db,
                {"local": item["project"]},
                "local",
                request["page"],
                offset=request["offset"],
                max_chars=8192,
            )
    if action not in ("sessions", "overview") or (action == "overview" and request):
        raise ValueError
    with ExitStack() as stack:
        sessions = Counter()
        turns = Counter()
        folders = []
        sources = {}
        for name, path in copies.items():
            if machine and name != machine:
                continue
            db = stack.enter_context(tr.connect(path))
            db.execute("BEGIN")
            projects = _projects(db, home)
            for root, info in projects.items():
                if name != local:
                    info.update(id=digest([name, root]), exportable=False, scope=None)
                if replica:
                    info["name"] += " · " + name
                folders.append(info)
            sources[name] = (db, projects, name != local)
            if action == "overview":
                for a, n, total in db.execute("""SELECT agent,count(*),sum(n) FROM
                  (SELECT agent,session_id,project,count(*) AS n FROM turns GROUP BY agent,session_id,project)
                  GROUP BY agent"""):
                    sessions[a] += n
                    turns[a] += total
        if action == "sessions":
            return _sessions(sources, **request)
        return {
            "machines": list(copies),
            "agents": [
                {"name": a, "sessions": sessions[a], "turns": turns[a]}
                for a in sorted(sessions)
            ],
            "projects": sorted(folders, key=lambda r: r["name"].casefold()),
            "mode": settings(home)["mode"],
        }


def team(home, request):
    if not owner(home) or settings(home)["mode"] != "team":
        raise ValueError
    projects = json.loads((home / "projects.json").read_bytes())
    if request:
        if (
            set(request) != {"scope", "publisher", "minimum", "audience"}
            or request["scope"] not in projects
        ):
            raise ValueError
        if not re.fullmatch("[a-fA-F0-9]{64}", request["publisher"]):
            raise ValueError
        drive_projects.configure(home, **request, automatic=True)
    profiles = drive_projects._profiles(home)
    rows = []
    for scope, root in projects.items():
        path = Path(root) / ".tape/findings.json"
        exists = (
            path.is_file() and not path.is_symlink() and not path.parent.is_symlink()
        )
        row = {"scope": scope, "status": "detected" if exists else "local"}
        if scope in profiles:
            try:
                history = drive_projects._project(
                    home, scope, profiles[scope], offline=True
                ).current()
                row.update(status="verified", findings=history.rows)
            except Exception:  # noqa: BLE001 - untrusted manifests fail closed per project
                row["status"] = "unavailable"
        rows.append(row)
    return {"projects": rows}
