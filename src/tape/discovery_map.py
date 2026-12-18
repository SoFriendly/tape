"""Read-only leads to existing Studio tools, without raw sessions or network fetches."""

import json
import re
import sqlite3
from collections import Counter, defaultdict

from . import approved, bench_evidence, catalog, drive_projects, machines
from .peer import digest
from .source_time import dated_question, exclusive_before, through


def find(
    home,
    query="",
    scope="",
    as_of="",
    offset=0,
    limit=10,
    *,
    include_carts=False,
    include_transcripts=False,
    agent="",
):
    if (
        not isinstance(query, str)
        or len(query) > 1200
        or (query and not query.strip())
        or not isinstance(scope, str)
        or type(offset) is not int
        or offset < 0
        or type(limit) is not int
        or not 1 <= limit <= 50
    ):
        raise ValueError
    query, inferred = dated_question(query)
    if inferred and as_of not in ("", inferred):
        raise ValueError("Conflicting dates")
    as_of = inferred or as_of
    visible = through(as_of) if as_of != "" else None
    projects = catalog.projects(home)
    remote = machines.peer(home, include_shared=True)
    scopes = projects.keys() | remote["reports"].keys()
    if scope:
        if scope not in scopes:
            raise ValueError
        scopes = {scope}
    leads = []
    missing = set()
    errors = (OSError, ValueError, TypeError, KeyError, sqlite3.Error)
    if (
        include_carts
        and (home / "shared-carts").is_dir()
        and (not scope or scope in projects)
    ):
        from .shared_carts import inventory

        try:
            for copy in inventory(home, scope):
                if query and copy["contributor"].casefold() not in query.casefold():
                    continue
                args = {"scope": copy["scope"], "cart": copy["cart"]}
                if as_of:
                    args["as_of"] = as_of
                leads.append(
                    {
                        "tool": "shared_history",
                        "arguments": args,
                        "contributor_label": copy["contributor"],
                    }
                )
        except errors:
            missing.add("shared_history")
    for name in sorted(scopes & projects.keys()):
        path = home / "approved" / (digest([name, projects[name]]) + ".cart")
        if name not in remote.get("shared", {}) and not path.exists():
            continue
        try:
            result = approved.recall(home, name, query=query, as_of=as_of)
            if query:
                topics = [r["topic"] for r in result["candidates"]]
            else:
                topics = result["topics"]
            for topic in topics:
                args = {"scope": name, "topic": topic}
                if as_of:
                    args["as_of"] = as_of
                leads.append({"tool": "approved_recall", "arguments": args})
        except errors:
            missing.add("approved_recall")
    cfg = home / "bench.json"
    if not query and not visible and cfg.is_file():
        try:
            settings = json.loads(cfg.read_bytes())
            workspaces = sorted(
                k
                for k in projects
                if k in scopes and projects[k] in settings["workspaces"]
            )
            if workspaces:
                data = bench_evidence.load(home)
                entry = {"tool": "bench_recall", "workspaces": workspaces}
                leads.append(
                    entry | {"arguments": {}, "findings": len(data["findings"])}
                )
        except errors:
            missing.add("bench_recall")
    if not visible:
        try:
            for name in drive_projects.recall(home)["projects"]:
                if name not in scopes:
                    continue
                if query:
                    try:
                        hit = drive_projects.recall(
                            home, name, question=query, offline=True
                        )["evidence"]
                    except Exception:  # noqa: BLE001 - isolate untrusted manifests, never fall back to online resolution
                        missing.add("drive_recall")
                        continue
                    if hit:
                        src = hit["source"]
                        leads.append(
                            {
                                "tool": "drive_recall",
                                "arguments": {
                                    "scope": name,
                                    "sha256": src["sha256"],
                                    "turn": src["turn"],
                                },
                            }
                        )
                else:
                    leads.append(
                        {
                            "tool": "drive_recall",
                            "arguments": {"scope": name},
                            "configured_only": True,
                        }
                    )
        except errors:
            missing.add("drive_recall")
    # A check inventory is not a general-purpose match for a question about an experiment.
    tokens = set(re.findall(r"[a-z]+", query.casefold()))
    runners = tokens.intersection(machines.RUNNERS)
    if not query or runners:
        local = (
            (home / "machine").read_text().strip()
            if (home / "machine").exists()
            else "Local"
        )
        checks = []
        for name in sorted(scopes):
            try:
                records = machines.local_rows(home, name) if name in projects else []
            except errors:
                records = []
                missing.add("check_history")
            counts = defaultdict(Counter)
            for machine, rows in [
                (local, records),
                (remote["machine"], remote["reports"].get(name, [])),
            ]:
                for row in rows:
                    if visible and not visible(row["source"]["timestamp"]):
                        continue
                    key = row["subject"]
                    if not runners or key in runners:
                        counts[key][machine] += 1
            for runner, by_machine in sorted(counts.items()):
                args = {"scope": name, "runner": runner}
                if visible:
                    args["before"] = exclusive_before(as_of)
                checks.append(
                    {
                        "tool": "check_history",
                        "arguments": args,
                        "reports_by_machine": dict(by_machine),
                    }
                )
        leads.extend(checks)
    if include_transcripts:
        from pathlib import Path

        from . import owner_sync
        from . import transcripts as tr

        try:
            policy = home / "personal.json"
            if (
                not policy.is_symlink()
                and policy.is_file()
                and tr.enabled(home)
                and agent
                and agent in json.loads(policy.read_bytes())
            ):
                raw = json.loads(policy.read_bytes())[agent] is True
                readable = tr.read_projects(home, agent, raw=raw)
                if query:
                    target_scopes = {
                        k: v for k, v in readable.items() if k in scopes
                    }
                    if target_scopes:
                        with tr.connect(tr.archive_path(Path.home().resolve())) as db:
                            db.execute("BEGIN")
                            params = {
                                "query": query,
                                "scope": scope if scope in target_scopes else "",
                                "cross_project": not scope,
                                "limit": min(limit, 5),
                                "as_of": as_of,
                            }
                            hits = owner_sync.query(
                                home, db, target_scopes, tr.search, params, raw
                            )["hits"]
                        for hit in hits:
                            leads.append(
                                {
                                    "tool": "page_read",
                                    "arguments": {
                                        "scope": hit["scope"],
                                        "page_id": hit["page_id"],
                                    },
                                    "seek_arguments": {
                                        "scope": hit["scope"],
                                        "page_id": hit["page_id"],
                                        "window": 3,
                                    },
                                    "excerpt": hit["excerpt"],
                                    "role": hit["role"],
                                    "agent": hit["agent"],
                                    "timestamp": hit["timestamp"],
                                }
                            )
                elif readable:
                    leads.append(
                        {
                            "tool": "personal_search",
                            "arguments": {"scope": scope} if scope else {"cross_project": True},
                            "projects": sorted(readable),
                        }
                    )
        except errors:
            missing.add("personal_search")
    return {
        "leads": leads[offset : offset + limit],
        "total": len(leads),
        "unavailable_sources": sorted(missing),
        "peer_snapshot": remote["time"],
        "limits": "Directory only. Open and verify sources before answering. Queries search approved topics, explicit runner names, Drive releases, and full transcripts when enabled. Follow transcript hits with page_read or personal_seek(window=3).",
    }
