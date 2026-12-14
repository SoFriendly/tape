"""Compare a recorded PR merge to a consumer's committed dependency pin."""

import os
import re
import subprocess
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from .ci import NAME, REV
from .github_refs import canonical


def commit(value):
    return isinstance(value, str) and REV.fullmatch(value) is not None


def parents(rows, project):
    project = canonical(project)
    graph = {}
    for row in rows:
        if row["kind"] != "commit" or canonical(row["project"]) != project:
            continue
        key = row["ref"]
        links = row.get("parents")
        if (
            not commit(key)
            or row["sha"] != key
            or key in graph
            or not isinstance(links, list)
            or not all(commit(link) for link in links)
        ):
            return {}
        graph[key] = links
    return graph


def ancestors(graph, pin):
    """Only a complete, acyclic ancestry supports a negative answer."""
    if pin not in graph:
        return None
    visited = {}
    pending = [pin]
    while pending:
        key = pending.pop()
        if key in visited:
            continue
        if key not in graph:
            return None
        visited[key] = graph[key]
        pending.extend(graph[key])
    try:
        TopologicalSorter(visited).prepare()
    except CycleError:
        return None
    return visited.keys()


def gitlink(repo, path, *, prefix=None):
    if not all(NAME.fullmatch(part) for part in path.split("/")):
        raise ValueError("Expected a committed dependency path")

    def git(*args):
        return (
            subprocess.check_output(
                ["git", "--no-replace-objects", "-C", str(repo), *args],
                env={
                    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                    "GIT_CEILING_DIRECTORIES": str(Path(repo).resolve().parent),
                    "GIT_NO_LAZY_FETCH": "1",
                    "GIT_TERMINAL_PROMPT": "0",
                },
                timeout=3,
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
        )

    if prefix is None:
        head = git("rev-parse", "--verify", "HEAD^{commit}")
    else:
        if not isinstance(prefix, str) or not re.fullmatch("[a-f0-9]{7,64}", prefix):
            raise ValueError("Invalid object prefix")
        head = git("rev-parse", "--disambiguate=" + prefix)
        if (
            not commit(head)
            or not head.startswith(prefix)
            or git("cat-file", "-t", head) != "commit"
        ):
            raise ValueError("No unique local commit")
    if not commit(head):
        raise ValueError
    mode, _, name = git("ls-tree", head, "--", path).partition("\t")
    if name != path or not mode.startswith("160000 commit ") or not commit(mode[14:]):
        raise ValueError("Expected a committed dependency")
    return head, mode[14:]


def annotate(history, result, project, repo, path):
    if result.get("reference") != "exact":
        return result
    match = result["matches"][0]
    if (
        not project
        or match["kind"] != "pr"
        or match["state"] != "merged"
        or not match["url"]
        .lower()
        .startswith("https://github.com/" + canonical(project) + "/pull/")
    ):
        return result
    result["ancestry"] = {"included": None}
    try:
        head, pin = gitlink(repo, path)
    except (OSError, ValueError, subprocess.SubprocessError):
        return result
    merge = match["merge_sha"]
    if not commit(merge):
        return result
    result["ancestry"].update(consumer=head, pin=pin, merge=merge)
    reachable = ancestors(parents(history.rows, project), pin)
    if reachable is not None:
        included = merge in reachable
        result["ancestry"]["included"] = included
        match["advice"] = (
            "Merge commit is in the committed dependency history. Reverts and built versions are unverified."
            if included
            else "Merge commit is absent from the committed dependency history. Equivalent changes may exist."
        )
    return result


def local_ancestry(repo, merge, pin):
    """Read only complete local Git history, without asking a remote for missing objects."""
    if not commit(merge) or not commit(pin):
        return None

    def run(*args):
        return subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo), *args],
            env={
                **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                "GIT_CEILING_DIRECTORIES": str(Path(repo).resolve().parent),
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_TERMINAL_PROMPT": "0",
            },
            timeout=3,
            capture_output=True,
            check=False,
        )

    try:
        if run("rev-parse", "--is-shallow-repository").stdout.strip() != b"false":
            return None
        code = run("merge-base", "--is-ancestor", merge, pin).returncode
        return code == 0 if code in (0, 1) else None
    except (OSError, subprocess.SubprocessError):
        return None
