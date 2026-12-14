"""Owner-selected workspace discovery. Never read Git messages, remotes or file content."""

import json
import re
import subprocess
from hashlib import sha256
from pathlib import Path

from .inclusion import commit
from .personal import _identity

SKIP = {"node_modules", "vendor", "build", "dist", "__pycache__", "venv", "target"}


def projects(home):
    explicit = json.loads((home / "projects.json").read_text())
    path = home / "discovered.json"
    if not path.is_file():
        return explicit
    return {**json.loads(path.read_text()), **explicit}


def children(root):
    if not root.is_dir() or root.is_symlink():
        return
    for path in sorted(root.iterdir()):
        if (
            path.name.startswith(".")
            or path.name in SKIP
            or path.is_symlink()
            or not path.is_dir()
        ):
            continue
        # Do not follow submodules, linked worktrees or gitdir redirects.
        git = path / ".git"
        if git.is_symlink() or git.is_file():
            continue
        yield path


def discover(home):
    explicit = json.loads((home / "projects.json").read_text())
    policy = home / "roots.json"
    if not policy.is_file():
        return explicit
    config = json.loads(policy.read_text())
    paths = dict(explicit)
    existing = set(explicit.values())
    for entry in config["roots"]:
        root = Path(entry)
        if not root.is_absolute() or root.resolve() != root:
            continue
        if not root.is_dir():
            for label, value in projects(home).items():
                path = Path(value)
                if (
                    path.is_relative_to(root)
                    and not set(path.relative_to(root).parts).intersection(
                        config.get("exclude", [])
                    )
                    and label not in paths
                ):
                    paths[label] = value
                    existing.add(value)
            continue
        for folder in children(root):
            if folder.name in config.get("exclude", []):
                continue
            candidates = [folder]
            if not (folder / ".git").exists():
                candidates.extend(
                    p
                    for p in children(folder)
                    if (p / ".git").is_dir() or folder.name in config.get("groups", [])
                )
            for p in candidates:
                if str(p) in existing or p.name in config.get("exclude", []):
                    continue
                label = "--".join(p.relative_to(root).parts)
                slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", label).strip("-._") or "project"
                if slug in paths or slug != label or len(slug) > 64:
                    slug = slug[:50] + "-" + sha256(str(p).encode()).hexdigest()[:12]
                paths[_identity(slug)] = str(p)
                existing.add(str(p))
    return paths


def recent(path):
    """Bounded first-parent context, in traversal order, even with skewed commit dates."""
    if path.is_symlink() or not path.is_dir():
        return None
    git = path / ".git"
    if git.is_symlink() or not git.is_dir():
        return []
    try:
        result = subprocess.run(
            [
                "/usr/bin/git",
                "--no-replace-objects",
                "-C",
                str(path),
                "rev-list",
                "--timestamp",
                "--first-parent",
                "-10",
                "HEAD",
                "--",
            ],
            env={
                "PATH": "/usr/bin:/bin",
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_ALLOW_PROTOCOL": "",
                "GIT_OPTIONAL_LOCKS": "0",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
            },
            capture_output=True,
            timeout=3,
            check=True,
            text=True,
        )
        return [
            [int(t), sha]
            for t, sha in (line.split() for line in result.stdout.splitlines())
        ]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def validate_catalog(data):
    if not isinstance(data, dict) or len(data) > 4096:
        raise ValueError
    for scope, revisions in data.items():
        _identity(scope)
        if revisions is None:
            continue
        if not isinstance(revisions, list) or len(revisions) > 10:
            raise ValueError
        for row in revisions:
            if (
                not isinstance(row, list)
                or len(row) != 2
                or type(row[0]) is not int
                or not 0 <= row[0] <= 253402300799
                or not commit(row[1])
            ):
                raise ValueError
    return data


def catalog(home):
    path = home / "catalog.json"
    return validate_catalog(json.loads(path.read_text())) if path.is_file() else {}


def refresh(home):
    from .studio import atomic

    paths = discover(home)
    values = validate_catalog({k: recent(Path(v)) for k, v in paths.items()})
    atomic(home / "discovered.json", paths)
    atomic(home / "catalog.json", values)
    return paths


def search(home, query="", offset=0, limit=20):
    from .machines import peer

    if not 1 <= limit <= 50 or offset < 0 or len(query) > 128:
        raise ValueError
    remote = peer(home)
    local = (home / "machine").read_text().strip()
    rows = []
    for machine, inventory in [
        (local, catalog(home)),
        (remote["machine"], remote.get("catalog", {})),
    ]:
        for scope, history in inventory.items():
            if query.casefold() not in scope.casefold():
                continue
            rows.append(
                {
                    "scope": scope,
                    "machine": machine,
                    "available": history is not None,
                    "recent": (history or [])[: 10 if query == scope else 1],
                }
            )
    rows.sort(
        key=lambda r: (
            r["scope"].casefold() != query.casefold(),
            r["scope"].casefold(),
            r["machine"],
        )
    )
    return {
        "total": len(rows),
        "projects": rows[offset : offset + limit],
        "limits": "Recent first-parent [Unix time, commit ID] pairs. A folder can have no Git history. Test reports are separate.",
    }
