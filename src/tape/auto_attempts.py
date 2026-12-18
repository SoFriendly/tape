"""Private, bounded evidence from completed edits. Never execute a logged command."""

import hashlib
import json
import os
import re
import shlex
import tempfile
from datetime import datetime
from pathlib import Path

from . import antigravity, experiment
from .statements import message


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def revision(value):
    return (
        value
        if isinstance(value, str) and re.fullmatch("[0-9a-f]{7,64}", value)
        else None
    )


def filename(root, raw):
    if not isinstance(raw, str) or len(raw) > 240:
        return None
    path = Path(raw)
    if path.is_absolute():
        if not path.is_relative_to(root):
            return None
        path = path.relative_to(root)
    name = str(path)
    if (
        not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9./_-]{0,119}", name)
        or any(p.startswith(".") for p in path.parts)
        or re.search(
            r"(?i)password|credential|secret|token|auth[_-]?key|api[_-]?key|private[_-]?key|bearer|gh[pousr]_|sk-|AKIA|[a-z0-9]{25}|\.(?:env|pem|p12|key|keystore)\b",
            name,
        )
    ):
        return None
    return name


# Closed vocabularies only. No command arguments, arbitrary assignments or prose.
_TAGS = {
    "board": "x4pro|x4|esp32s3|esp32|rp2040|pico|uno|stm32|raspberrypi",
    "controller": "ssd1683|ssd1680|uc8179|uc8151|il0373|it8951",
    "os": "linux|windows|macos|darwin|ios|android|ubuntu",
}


def conditions(text):
    tags = {}
    for key, values in _TAGS.items():
        match = re.search(
            r"(?i)\b" + key + r"\s*[:=]\s*(" + values + r")(?![\w-])", text
        )
        if match:
            tags[key] = match[1].lower()
    for k, v in re.findall(
        r"(?i)\b(sdk_sha|dependency_sha)\s*[:=]\s*([a-f0-9]{40})\b", text
    ):
        tags[k.lower()] = v.lower()
    return tags


_CHECK = re.compile(
    r"(?:^|[\s;/])(?:pytest|unittest|xcodebuild|(?:npm|pnpm|yarn|cargo|swift|go|make|node|bun|deno|gradle|uv)\s+(?:run\s+)?(?:test|build|check|lint)(?:\.js)?|tsc|ruff check)\b"
)
_FAILED = re.compile(
    r"(?m)^(?:=+ )?([1-9]\d{0,4} failed(?:, \d{1,5} (?:passed|subtests passed|skipped|deselected|xfailed|warnings?|errors?))*)(?= in | =|$)"
)


def is_observation(text):
    """Classify a short human regression/problem observation using the local model."""
    from . import classifier

    if (
        not isinstance(text, str)
        or not 4 <= len(text.strip()) <= 64
        or "\n" in text
        or "?" in text
        or not text.isprintable()
        or not classifier.available()
    ):
        return False
    pred = classifier.predict("outcome", text.strip(" ,;."))
    return bool(pred and pred[0] in ("regression", "problem"))


def writes(cmd):
    # Literal redirections, patch paths and simple pathlib assignments only.
    for m in re.finditer(
        r'(?m)^(?:cat\s*>>?\s*|\*\*\* (?:Update|Add|Delete) File: )["\']?([\w./-]+)',
        cmd,
    ):
        yield m[1]
    for m in re.finditer(
        r"""(?m)(?:^|;)\s*(?:(\w+)\s*=\s*)?Path\(['"]([\w./-]+)['"]\)""", cmd
    ):
        tail = cmd[m.end() :]
        if (not m[1] and tail.startswith(".write_text(")) or (
            m[1]
            and re.search(
                r"\b" + re.escape(m[1]) + r"\.write_text\(",
                re.split(r"(?m)(?:^|;)\s*" + re.escape(m[1]) + r"\s*=", tail, 1)[0],
            )
        ):
            yield m[2]
    for m in re.finditer(r"(?m)^sed -i (?:'' )?'[^'\n]*' ([\w./-]+)", cmd):
        yield m[1]


def restored(cmd, files):
    if not re.fullmatch(r"git (?:checkout -- |restore |reset )[\w./ -]+", cmd.strip()):
        return []
    args = shlex.split(cmd)[2:]
    if cmd.startswith("git reset "):
        # Plain reset (including path-limited reset) only affects the index.
        return list(files) if args in (["--hard"], ["--hard", "HEAD"]) else []
    if any(v.startswith("-") and v not in ("--", "--worktree") for v in args):
        return []
    return [
        f
        for f in files
        if any(v == "." or f == v or f.startswith(v.rstrip("/") + "/") for v in args)
    ]


def edit_root(root, raw, roots):
    """An absolute edit can belong to a second independently registered checkout."""
    if not isinstance(raw, str) or not Path(raw).is_absolute():
        return root
    for parent in Path(raw).parents:
        if str(parent) in roots:
            return str(parent)
    return root


def hook_patch(args):
    """Codex supplies command on PreToolUse. Older integrations use input or patch."""
    for field in ("command", "input", "patch"):
        if field in args:
            value = args[field]
            return value if isinstance(value, str) else ""
    return ""


def patch_edits(text):
    path = None
    minus, plus = [], []
    for line in [*text.splitlines(), ""]:
        if path and line.startswith("-"):
            minus.append(line[1:])
        elif path and line.startswith("+"):
            plus.append(line[1:])
        else:
            if path and (minus or plus):
                yield path, "\n".join(minus), "\n".join(plus)
            minus, plus = [], []
            if line.startswith("*** "):
                path = (
                    line.removeprefix("*** Update File: ")
                    if line.startswith("*** Update File: ")
                    else None
                )


def change_keys(old, new):
    """Bounded private fingerprints. Never keep the source or encode a file as a quote."""
    from difflib import SequenceMatcher

    if not isinstance(old, str) or not isinstance(new, str) or old == new:
        return {}

    def signature(left, right):
        return digest(json.dumps([left, right]))

    keys = {signature(old, new): signature(new, old)}
    if len(old) + len(new) > 64000:
        return keys
    a, b = old.splitlines(), new.splitlines()
    if max(len(a), len(b)) > 500:
        return keys
    for kind, i, j, k, l in SequenceMatcher(None, a, b).get_opcodes():
        if kind == "equal" or (kind == "replace" and j - i != l - k):
            continue
        for n in range(max(j - i, l - k)):
            left = a[i + n] if i + n < j else ""
            right = b[k + n] if k + n < l else ""
            if (
                left.strip() != right.strip()
                and len(re.findall("[A-Za-z0-9]", left or right)) >= 10
            ):
                keys[signature(left, right)] = signature(right, left)
                if len(keys) >= 64:
                    return keys
    return keys


class Trace:
    def __init__(self, agent, session, root, sha=None):
        self.agent, self.session, self.root = agent, session, root
        self.sha = revision(sha)
        self.files = {}
        self.tags = {}
        self.cards = []
        self.baseline = None
        self.edit_times = {}
        self.changes = {}
        self.feedback = {}
        self.turn = 0
        self.ts = 0

    def record(self, outcome, files, kind, quote):
        if not files or not self.ts:
            return
        files = list(files)[:8]
        first = files[0]
        title = self.files[first][2] + first
        if len(files) > 1:
            title += f" and {len(files) - 1} more"
        self.cards.append(
            {
                "type": "personal_auto",
                "attempted_change": title,
                "outcome": outcome,
                "evidence": {
                    "kind": kind,
                    "quote": quote,
                    "session": self.session,
                    "turn": self.turn,
                    "edit_turn": self.files[first][0],
                },
                "touched_files": files,
                "git_sha": self.sha,
                "timestamp": self.ts,
                "agent": self.agent,
                "conditions": self.tags.copy(),
                **(
                    {
                        "changes": {
                            f: self.files[f][3] for f in files if self.files[f][3]
                        }
                    }
                    if any(self.files[f][3] for f in files)
                    else {}
                ),
            }
        )

        if outcome in ("improved", "passed_check"):
            self.cards[-1]["evidence"]["edit_time"] = self.edit_times[first]

    def prompt(self, text):
        if not isinstance(text, str):
            return
        self.baseline = None
        from . import classifier
        from .auto_recall import _SENSITIVE

        stripped = text.strip()
        if (
            stripped
            and len(stripped) < 320
            and "?" not in stripped
            and classifier.available()
        ):
            sentences = [
                s.strip()
                for s in re.split(r"(?<=[.!])\s+|\n+", stripped)
                if s.strip() and not _SENSITIVE.search(s)
            ]
            if sentences:
                preds = classifier.predict_batch("attempt_feedback", sentences) or []
                for sentence, (label, _conf) in zip(sentences, preds, strict=True):
                    if label == "reject":
                        parts = re.split(r"[,.;!]+", sentence, maxsplit=1)
                        if len(self.files) == 1 and len(parts) == 2:
                            lead = parts[0].strip()
                            if is_observation(lead):
                                self.feedback[next(iter(self.files))] = (
                                    self.turn,
                                    lead,
                                )
                        self.record("rejected", self.files, "user", sentence)
                        return
        self.files.clear()
        self.feedback.clear()
        self.tags = conditions(text)

    def edit(self, raw, old=None, new=None):
        if self.files:
            self.baseline = None
        f = filename(self.root, raw)
        if not f:
            self.baseline = None
            return
        self.edit_times[f] = self.ts
        pair = (
            (digest(old), digest(new))
            if isinstance(old, str) and isinstance(new, str) and old != new
            else None
        )
        keys = change_keys(old, new)
        history = self.changes.setdefault(f, {})
        undone = [reverse for reverse in keys.values() if reverse in history]
        if undone:
            prev = history[undone[0]]
            matches = [k for k in undone if history[k] == prev]
            self.files[f] = (*prev[:3], matches)
            self.record(
                "reverted",
                [f],
                "edit",
                "inverse edit" if prev[1] == pair[::-1] else "line change reversed",
            )
            if self.ts:
                self.cards[-1]["evidence"]["edit_time"] = prev[3]
            if self.ts and f in self.feedback:
                turn, quote = self.feedback[f]
                self.cards[-1]["feedback"] = {"turn": turn, "quote": quote}
            for k in undone:
                del history[k]
            self.files.pop(f)
        self.feedback.pop(f, None)
        summary = "Edited "
        if pair:
            # Only retain closed-set transitions. Raw source and literals stay private.
            for feature in (
                "delta_cache",
                "cache",
                "compression",
                "prefetch",
                "batching",
                "streaming",
                "parallel",
                "retry",
                "rotation",
                "refresh",
                "buffering",
                "logging",
            ):
                for before, after, action in (
                    ("false", "true", "Enabled"),
                    ("true", "false", "Disabled"),
                ):

                    def flag(value, feature=feature):
                        return rf"(?i)\b{feature}\s*[:=]\s*{value}\b"

                    if re.search(flag(before), old) and re.search(flag(after), new):
                        summary = f"{action} {feature} in "
            timeout = r"(?i)\s*(timeout(?:_seconds|_ms)?)\s*[:=]\s*([0-9]{1,5})\s*"
            prior, updated = re.fullmatch(timeout, old), re.fullmatch(timeout, new)
            if prior and updated and prior[1] == updated[1] and prior[2] != updated[2]:
                summary = f"{prior[1].lower()} {prior[2]} → {updated[2]} in "
        if not undone:
            self.files[f] = (self.turn, pair, summary, list(keys))
        for key in keys:
            history[key] = (self.turn, pair, summary, self.ts)
        if not keys or len(history) > 4096:
            history.clear()

    def tool(self, name, args, out, ok):
        if name in (
            "Edit",
            "Write",
            "MultiEdit",
            "edit",
            "write",
            "write_to_file",
            "replace_file_content",
            "multi_replace_file_content",
        ):
            if ok:
                self.edit(
                    args.get("file_path")
                    or args.get("filePath")
                    or args.get("TargetFile"),
                    args.get(
                        "old_string", args.get("oldString", args.get("TargetContent"))
                    ),
                    args.get(
                        "new_string",
                        args.get("newString", args.get("ReplacementContent")),
                    ),
                )
            else:
                self.baseline = None
            return
        if name not in (
            "Bash",
            "bash",
            "exec_command",
            "shell_command",
            "run_command",
            "apply_patch",
            "exec",
        ):
            self.baseline = None
            return
        cmd = args.get("cmd", args.get("command", args.get("CommandLine", "")))
        if not isinstance(cmd, str) or args.get("workdir", str(self.root)) != str(
            self.root
        ):
            self.baseline = None
            return
        if name != "apply_patch":
            experiment.observe(self, cmd, out, ok)
        if re.search(r"(?:^|[;&\n])\s*(?:cd |git -C )", cmd):
            return
        if cmd.strip() == "git rev-parse HEAD" and ok:
            self.sha = revision(out.strip().splitlines()[-1] if out.strip() else "")
            self.files.clear()
            return
        if re.search(
            r"(?:^|[;&\n])\s*git (?:switch|commit|pull|rebase|merge|checkout (?!--)|reset --hard (?!HEAD))\b",
            cmd,
        ):
            self.sha = None
            self.files.clear()
            self.changes.clear()
            return
        if name == "apply_patch" and not ok:
            self.baseline = None
        if ok and name == "apply_patch":
            for path, old, new in patch_edits(cmd):
                self.edit(path, old, new)
            for path in writes(cmd):
                if filename(self.root, path) not in self.changes:
                    self.edit(path)
            return
        if ok and (undo := restored(cmd, self.files)):
            self.record("reverted", undo, "git", "git " + cmd.split()[1])
            for f in undo:
                del self.files[f]
            return
        failed = _FAILED.search(out) if _CHECK.search(cmd) else None
        if ok or failed:
            for f in writes(cmd):
                self.edit(f)
        if not self.files or not _CHECK.search(cmd):
            return
        self.tags.update(conditions(cmd.splitlines()[-1]))
        code = re.search(
            r"(?im)^(?:Exit code |Process exited with code )[1-9]\d{0,2}\b", out
        )
        if failed or (ok is False and code):
            self.record(
                "failed_check",
                self.files,
                "check",
                (failed or code)[1 if failed else 0],
            )


def result_text(value):
    if isinstance(value, list):
        return "\n".join(
            v["text"]
            for v in value
            if isinstance(v, dict) and isinstance(v.get("text"), str)
        )
    return value if isinstance(value, str) else ""


def traces(path, agent, roots):
    """One trace per exact registered working directory. Session pointers are hashes."""
    active = None
    sha = None
    pending = {}
    helpers = {}
    found = {}
    session = digest(str(path))
    if path.name.startswith("agent-") or "subagents" in path.parts:
        return []
    with path.open("rb") as stream:
        for turn, line in enumerate(stream):
            if not line.endswith(b"\n"):
                break
            try:
                r = json.loads(line)
                if not isinstance(r, dict) or r.get("isSidechain"):
                    continue
                p = r.get("payload") or {}
                if agent == "codex" and r.get("type") in (
                    "session_meta",
                    "turn_context",
                ):
                    if r["type"] == "session_meta":
                        if (
                            isinstance(p.get("source"), dict)
                            and "subagent" in p["source"]
                        ):
                            return []
                        sha = (p.get("git") or {}).get("commit_hash")
                    if "cwd" in p and active != p["cwd"]:
                        active = p["cwd"]
                        pending.clear()
                        helpers.clear()
                        for tr in found.values():
                            tr.files.clear()
                            tr.baseline = None
                    continue
                stamp = datetime.fromisoformat(
                    r.get("timestamp") or r.get("created_at", "")
                )
                if stamp.tzinfo is None:
                    continue

                def trace(folder, sha=sha, active=active, stamp=stamp, turn=turn):
                    if folder not in roots:
                        return None
                    if folder not in found:
                        found[folder] = Trace(
                            agent, session, folder, sha if folder == active else None
                        )
                    t = found[folder]
                    t.ts, t.turn = stamp.timestamp(), turn
                    return t

                if agent in antigravity.ROOTS:
                    if r.get("status") != "DONE" or r.get("truncated_fields"):
                        continue
                    if r.get("source") in ("USER", "USER_EXPLICIT"):
                        for t in found.values():
                            trace(t.root).prompt(
                                antigravity._request(r) or r.get("content")
                            )
                    elif r.get("source") == "MODEL":
                        call = pending.pop(r.get("step_index"), None)
                        if call and r["type"] == call[0].upper():
                            name, args = call
                            target = args.get("TargetFile", "")
                            root = args.get("Cwd") or next(
                                (d for d in roots if Path(target).is_relative_to(d)),
                                None,
                            )
                            if t := trace(root):
                                t.tool(name, args, result_text(r.get("content")), True)
                        calls = r.get("tool_calls") or []
                        if len(calls) == 1:
                            args = {
                                k: antigravity.argument(v)
                                for k, v in calls[0]["args"].items()
                            }
                            pending[r["step_index"] + 1] = (calls[0]["name"], args)
                    continue
                if agent == "claude":
                    if r.get("cwd") and active != r["cwd"]:
                        active = r["cwd"]
                        pending.clear()
                        for tr in found.values():
                            tr.files.clear()
                            tr.baseline = None
                    t = trace(active)
                    if not t:
                        continue
                    t.prompt(message(r, agent))
                    for b in (r.get("message") or {}).get("content") or []:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "tool_use":
                            pending[b["id"]] = (b["name"], b["input"])
                        if b.get("type") == "tool_result" and (
                            call := pending.pop(b["tool_use_id"], None)
                        ):
                            folder = (
                                edit_root(active, call[1].get("file_path"), roots)
                                if call[0] == "Edit"
                                else active
                            )
                            trace(folder).tool(
                                *call,
                                result_text(b.get("content")),
                                not b.get("is_error"),
                            )
                    continue
                if r.get("type") != "response_item" or not active:
                    continue
                if m := message(r, agent):
                    trace(active)
                    for tr in found.values():
                        trace(tr.root).prompt(m)
                if p.get("type") in ("custom_tool_call", "function_call"):
                    name = p["name"]
                    folder = active
                    if name == "exec":
                        raw = p["input"]
                        # Resolve a literal stored shell helper, never evaluate JS.
                        store = re.match(r"""store\(['"](\w+)['"],""", raw)
                        if store:
                            helpers.pop(store[1], None)
                            if cd := re.search(r"""cmd:\s*["']cd ([\w/-]+);""", raw):
                                helpers[store[1]] = str(Path(active) / cd[1])
                        match = re.match(
                            r"""await eval\(load\(['"](\w+)['"]\)\)\(`([^`]+)`""", raw
                        )
                        if not match:
                            continue
                        folder = helpers.get(match[1])
                        args = {"cmd": match[2]}
                    elif name == "apply_patch":
                        args = {"cmd": p.get("input", "")}
                    else:
                        args = json.loads(p["arguments"])
                    if folder in roots:
                        pending[p["call_id"]] = (folder, name, args)
                elif p.get("type") in (
                    "custom_tool_call_output",
                    "function_call_output",
                ) and (call := pending.pop(p["call_id"], None)):
                    folder, name, args = call
                    out = result_text(p["output"])
                    ok = None
                    if name == "apply_patch" and out.startswith("{"):
                        meta = json.loads(out)
                        ok = meta.get("metadata", {}).get("exit_code") == 0
                    elif out.startswith("Success. Updated"):
                        ok = True
                    elif code := re.search(
                        r"(?m)^(?:Process exited with code |Exit code: )(\d+)", out
                    ):
                        ok = int(code[1]) == 0
                    trace(folder).tool(name, args, out, ok)
            except (KeyError, TypeError, ValueError, AttributeError, IndexError):
                continue
    return list(found.values())


def open_traces(db, folder):
    from .opencode_history import supports

    if not supports(db, {"part": {"id", "session_id", "time_updated", "data"}}):
        return []
    rows = {}
    has_messages = supports(
        db, {"message": {"session_id", "id", "data"}, "part": {"message_id"}}
    )
    role = "NULL"
    join = ""
    if has_messages:
        role = "json_extract(m.data,'$.role')"
        join = " LEFT JOIN message m ON m.id=p.message_id AND m.session_id=s.id "
    filt = "AND s.revert IS NULL" if supports(db, {"session": {"revert"}}) else ""
    for sid, updated, raw, author in db.execute(
        f"""SELECT s.id,p.time_updated,p.data,{role}
        FROM session s JOIN part p ON s.id=p.session_id {join}
        WHERE s.parent_id IS NULL AND s.directory=? {filt} ORDER BY s.id,p.time_updated,p.id""",
        (folder,),
    ):
        if sid not in rows:
            rows[sid] = Trace("opencode", digest(str(sid)), folder)
        t = rows[sid]
        t.turn += 1
        t.ts = updated / 1000
        v = json.loads(raw)
        if (
            author == "user"
            and v.get("type") == "text"
            and not (v.get("synthetic") or v.get("ignored"))
        ):
            t.prompt(v.get("text"))
        state = v.get("state") or {}
        args = state.get("input") or {}
        if state.get("status") not in ("completed", "error"):
            continue
        code = (state.get("metadata") or {}).get("exit")
        out = result_text(state.get("output") or state.get("error"))
        t.tool(v.get("tool"), args, out, state["status"] == "completed" and not code)
    return list(rows.values())


def private_dir(user, root, create=False):
    folder = user / ".tape-private" / "attempts" / digest(str(root))
    for d in [folder.parent.parent, folder.parent, folder]:
        if d.is_symlink():
            raise ValueError("Unexpected private storage link")
        if create:
            d.mkdir(mode=0o700, exist_ok=True)
        if d.exists() and (d.stat().st_uid != os.getuid() or d.stat().st_mode & 0o077):
            raise ValueError("Private storage must be owner-only")
    return folder


def save(user, trace):
    folder = private_dir(user, trace.root, bool(trace.cards))
    target = folder / (trace.session + ".json")
    if not trace.cards:
        target.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as tmp:
        json.dump(trace.cards, tmp)
    os.replace(tmp.name, target)


def read(user, root):
    rows = []
    for path in private_dir(user, root).glob("*.json"):
        if not path.is_symlink():
            rows.extend(json.loads(path.read_bytes()))
    return sorted(rows, key=lambda c: (c["timestamp"],c["evidence"]["session"],c["evidence"]["turn"]), reverse=True)
