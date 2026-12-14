"""TAPE Worm compares staged file transitions to open pull requests locally."""

import subprocess
from datetime import UTC, datetime
from hashlib import sha256

from .ci import REV
from .github import url
from .github_refs import canonical


def changes(repo, *args):
    raw = subprocess.check_output(
        [
            "git",
            "-c",
            "core.fsmonitor=false",
            "-C",
            str(repo),
            "diff",
            "--raw",
            "--no-abbrev",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "-z",
            *args,
            "--",
        ]
    )
    fields = raw.split(b"\0")[:-1]
    result = {}
    for meta, path in zip(fields[::2], fields[1::2], strict=True):
        _before, after, old, new, kind = meta.split()
        if kind not in (b"A", b"M") or not after.startswith(b"100") or old == new:
            continue
        result[path] = sha256(b"worm-v1\0" + meta + b"\0" + path).hexdigest()
    return result


def fingerprints(repo, base, head):
    if not all(REV.fullmatch(s) for s in [base, head]):
        raise ValueError("Expected two Git object IDs")
    try:
        common = (
            subprocess.check_output(
                ["git", "-C", str(repo), "merge-base", base, head],
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
        )
        return sorted(changes(repo, common, head).values())
    except subprocess.CalledProcessError:
        return None


def compare(history, project, staged, now=None):
    project = canonical(project)
    now = now or datetime.now(UTC)
    rows = [
        r
        for r in history.rows
        if r["project"].lower() == project
        and r["kind"] == "pr"
        and r["state"] == "open"
    ]
    staged_keys = set(staged.values())
    matched = []
    available = 0
    for row in rows:
        keys = row.get("worm_v1")
        if keys is None:
            continue
        available += 1
        pr_keys = set(keys)
        hits = pr_keys & staged_keys
        if hits:
            matched.append(
                {
                    "url": url(row),
                    "head": row["head"],
                    "snapshot": row["snapshot"],
                    "matching_files": len(hits),
                    "pr_files": len(pr_keys),
                    "staged_only": len(staged_keys - pr_keys),
                    "pr_only": len(pr_keys - staged_keys),
                    "draft": row["draft"],
                    "stale": not 0
                    <= (now - datetime.fromisoformat(row["snapshot"])).total_seconds()
                    <= 86400,
                }
            )
    return {
        "project": project,
        "staged_files": len(staged),
        "indexed": available,
        "open": len(rows),
        "matches": matched,
    }


def scan(history, project, repo):
    return compare(history, project, changes(repo, "--cached"))
