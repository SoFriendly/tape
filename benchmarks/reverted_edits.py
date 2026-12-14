"""Replay actual edit requests. Never execute a command from history or export source."""

import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tape import attempt_hook as hook
from tape import auto_attempts as aa


def patches(text):
    path = None
    minus = []
    plus = []
    for line in text.splitlines() + [""]:
        if path and line.startswith("-"):
            minus.append(line[1:])
        elif path and line.startswith("+"):
            plus.append(line[1:])
        else:
            if path and (minus or plus):
                yield path, "\n".join(minus), "\n".join(plus)
            minus, plus = [], []
            if line.startswith("*** "):
                path = line[17:] if line.startswith("*** Update File: ") else None


def line_changes(old, new):
    a, b = old.splitlines(), new.splitlines()
    if max(len(a), len(b)) > 2000:
        return
    for kind, i, j, k, l in SequenceMatcher(None, a, b).get_opcodes():
        if kind == "equal":
            continue
        for start, end in [(a[i:j], b[k:l])]:
            if len(start) == len(end):
                pairs = zip(start, end, strict=True)
            elif not start or not end:
                pairs = ((v, "") if start else ("", v) for v in start or end)
            else:
                continue
            for left, right in pairs:
                if (
                    left.strip() != right.strip()
                    and len(re.findall(r"[a-zA-Z0-9]", left or right)) >= 10
                ):
                    yield left, right


def event_changes(root, name, args):
    if name == "Edit":
        yield args["file_path"], args["old_string"], args["new_string"]
    if name == "apply_patch":
        yield from patches(args["input"])


def events(path, agent, counts):
    pending = {}
    sid = aa.digest(str(path))
    active = None
    prompt = 0
    with path.open("rb") as stream:
        for turn, line in enumerate(stream):
            if not line.endswith(b"\n"):
                continue
            try:
                r = json.loads(line)
                p = r.get("payload") or {}
                if agent == "codex" and r.get("type") in (
                    "session_meta",
                    "turn_context",
                ):
                    if isinstance(p.get("source"), dict) and "subagent" in p["source"]:
                        return
                    active = p.get("cwd", active)
                if agent == "claude":
                    if r.get("isSidechain"):
                        continue
                    active = r.get("cwd", active)
                if not active or not active.startswith("/"):
                    continue
                if not r.get("timestamp"):
                    continue
                stamp = datetime.fromisoformat(r["timestamp"])
                if stamp.tzinfo is None:
                    continue
                ts = stamp.timestamp()
                if aa.message(r, agent):
                    prompt = ts
                if agent == "claude":
                    blocks = (r.get("message") or {}).get("content")
                    if not isinstance(blocks, list):
                        continue
                elif r.get("type") == "response_item":
                    blocks = [p]
                else:
                    continue
                for b in blocks:
                    if not isinstance(b, dict):
                        continue
                    kind = b.get("type")
                    if kind in ("tool_use", "custom_tool_call", "function_call"):
                        name = b["name"]
                        counts[agent + "_calls"] += 1
                        if name not in ("Edit", "Write", "apply_patch"):
                            continue
                        args = b.get("input")
                        if name == "apply_patch":
                            args = (
                                {"input": args}
                                if isinstance(args, str)
                                else json.loads(b["arguments"])
                            )
                        key = b.get("id") if agent == "claude" else b["call_id"]
                        changes = set()
                        for file, old, new in event_changes(active, name, args):
                            if old == new or not (old.strip() or new.strip()):
                                continue
                            full = str(Path(active) / file)
                            changes.add((full, aa.digest(old), aa.digest(new)))
                            for a, b in line_changes(old, new):
                                changes.add((full, aa.digest(a), aa.digest(b)))
                        if (changes or name == "Write") and key:
                            event = {
                                "hook_event_name": "PreToolUse",
                                "tool_name": name,
                                "tool_input": args,
                            }
                            record = [
                                ts,
                                active,
                                sid,
                                event,
                                changes,
                                None,
                                agent,
                                key,
                                turn,
                                prompt,
                            ]
                            pending[key] = record
                            if name != "Write":
                                yield record
                    elif kind in (
                        "tool_result",
                        "custom_tool_call_output",
                        "function_call_output",
                    ):
                        req = pending.pop(b.get("tool_use_id", b.get("call_id")), None)
                        if req is None:
                            continue
                        ok = not b.get("is_error")
                        if agent == "codex":
                            out = aa.result_text(b["output"])
                            ok = out.startswith("Success. Updated") or (
                                out.startswith("{")
                                and json.loads(out).get("metadata", {}).get("exit_code")
                                == 0
                            )
                        if ok:
                            req[5] = (ts, turn)
                            if req[3]["tool_name"] == "Write":
                                # The original file is available only after the call.
                                # Use it solely for grading, never in the pre-edit event.
                                meta = r.get("toolUseResult")
                                args = req[3]["tool_input"]
                                if not isinstance(meta, dict) or not isinstance(
                                    meta.get("originalFile"), str
                                ):
                                    continue
                                old = meta["originalFile"]
                                new = args.get("content")
                                if (
                                    not isinstance(new, str)
                                    or not old
                                    or old == new
                                    or new != meta.get("content")
                                ):
                                    continue
                                full = str(Path(req[1]) / args["file_path"])
                                if full != str(Path(req[1]) / meta["filePath"]):
                                    continue
                                req[4].add((full, aa.digest(old), aa.digest(new)))
                                for left, right in line_changes(old, new):
                                    req[4].add(
                                        (full, aa.digest(left), aa.digest(right))
                                    )
                                yield req
            except (KeyError, TypeError, ValueError, AttributeError, IndexError):
                counts["skipped_lines"] += 1


def stream_match(mode, target, event, available, ts):
    """Project local cards into the wire schema without transmitting private histories."""
    from tape import drive_activity as live

    stream = "a" * 64
    changes = live.proposed(target, event)
    for c in available[:250]:
        if ts - c["timestamp"] > 90 * 86400:
            break
        if c["outcome"] != "reverted":
            continue
        item = live.attempt(target, stream, c)
        if item is None:
            continue
        tags = item["conditions"]
        if mode == "file" and tags["file"] in changes:
            return c, tags["file"]
        if mode == "fingerprint" and live.repeats(stream, tags, changes):
            return c, tags["file"]
    return None


def replay(proposals, cards, roots, temp, *, stop=True, mode="personal"):
    ordered = sorted(proposals, key=lambda r: (r[0], r[2], r[8]))
    updates = sorted([(r[5][0], i, r) for i, r in enumerate(ordered) if r[5]])
    done = {}
    reverted = {}
    cursor = 0

    totals = Counter()
    by_agent = defaultdict(Counter)
    for ts, root, sid, event, changes, success, agent, key, turn, prompt in ordered:
        while cursor < len(updates) and updates[cursor][0] < ts:
            _, _, r = updates[cursor]
            cursor += 1
            for f, a, b in sorted(r[4]):
                opposite = (r[1], f, b, a)
                if opposite in done and done[opposite] < r[0]:
                    reverted[opposite] = (r[2], r[5][1])
                done[r[1], f, a, b] = r[5][0]
        expected = {
            reverted[root, *change] for change in changes if (root, *change) in reverted
        }
        target = (
            aa.edit_root(root, event["tool_input"].get("file_path"), roots)
            if event["tool_name"] == "Edit"
            else root
        )
        available = [
            c
            for c in cards[target]
            if root in roots
            and c["timestamp"] < ts
            and (not stop or c["timestamp"] < prompt)
        ]
        if mode != "personal":
            hit = stream_match(mode, target, event, available, ts)
        else:
            aa.private_dir(temp, target, True)
            with (
                patch.object(hook, "read", return_value=available),
                patch.object(hook, "check", return_value="revision unknown"),
            ):
                note = hook.warning(
                    temp, target, event | {"session_id": sid}, now=ts, dedupe=True
                )
            hit = hook.match(target, event, available, ts) if note else None
        warned = False
        correct = False
        if hit:
            card, _ = hit
            e = card["evidence"]
            loc = (e["session"], e["turn"])
            warned = True
            correct = card["outcome"] == "reverted" and loc in expected
        for stats in (totals, by_agent[agent]):
            stats["proposals"] += 1
            stats["whole_file"] += event["tool_name"] == "Write"
            stats["routed"] += root != target
            stats["confirmed"] += int(bool(success))
            stats["repeats"] += bool(expected)
            stats["caught"] += correct
            stats["missed"] += bool(expected) and not correct
            stats["wrong"] += warned and not correct
            stats["wrong_on_repeat"] += warned and bool(expected) and not correct
            stats["negative"] += not expected
            stats["cross_session_repeats"] += bool(expected) and all(
                x[0] != sid for x in expected
            )
    return {
        "total": totals,
        "providers": by_agent,
        "reversed_transitions": len(reverted),
    }


def main():
    import sys

    subscriptions = "--subscriptions" in sys.argv
    counts = Counter()
    proposals = {}
    files = []
    roots = set()
    for base in ("tape-studio", "tape-local"):
        for config in ("projects.json", "discovered.json"):
            registry = Path.home() / ".local/share" / base / config
            if registry.is_file():
                roots.update(json.loads(registry.read_bytes()).values())
    for agent, folder in [("claude", ".claude/projects"), ("codex", ".codex/sessions")]:
        for path in sorted((Path.home() / folder).rglob("*.jsonl")):
            if (
                path.is_symlink()
                or path.name.startswith("agent-")
                or "subagents" in path.parts
            ):
                continue
            counts[agent + "_logs"] += 1
            for r in events(path, agent, counts):
                proposals.setdefault((agent, r[7]), r)
            files.append((path, agent))
    registered = roots.copy()
    roots.update(r[1] for r in proposals.values())

    def evaluate(allowed):
        cards = defaultdict(list)
        for path, agent in files:
            for t in aa.traces(path, agent, allowed):
                cards[t.root].extend(t.cards)
        for group in cards.values():
            group.sort(
                key=lambda c: (
                    c["timestamp"],
                    c["evidence"]["session"],
                    c["evidence"]["turn"],
                ),
                reverse=True,
            )
        with TemporaryDirectory() as tmp:
            if subscriptions:
                return {
                    mode: replay(
                        list(proposals.values()),
                        cards,
                        allowed,
                        Path(tmp).resolve(),
                        mode=mode,
                    )["total"]
                    for mode in ("file", "fingerprint")
                }
            stats = replay(
                list(proposals.values()), cards, allowed, Path(tmp).resolve()
            )
        stats["cards"] = Counter(
            c["outcome"] for group in cards.values() for c in group
        )
        return stats

    result = evaluate(roots)
    result["existing_registry_only"] = (
        evaluate(registered) if subscriptions else evaluate(registered)["total"]
    )
    result["already_registered"] = sum(r[1] in registered for r in proposals.values())
    result["scan"] = counts
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
