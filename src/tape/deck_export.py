"""Explicit, local conversation copies. No connection to Drive or peer exchange."""

import json
import secrets
import time
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

from . import deck_history as history
from . import transcripts as tr


def _dialogue(item, tools):
    """Mixed messages may include tool calls, reasoning or attachments."""
    original = item["original"]
    provider = item["agent"]
    if tools and item["role"].startswith("tool"):
        return item["text"]
    if provider in ("claude", "codex") and isinstance(original, str):
        row = json.loads(original)
        if provider == "claude":
            parts = (row.get("message") or {}).get("content")
        else:
            parts = row.get("payload", {}).get("content")
    elif provider == "opencode" and isinstance(original, dict):
        parts = [json.loads(p["data"]) for p in original.get("parts", [])]
        meta = json.loads(original.get("message", original).get("data", "{}"))
        if meta.get("text"):
            parts.insert(0, meta["text"])
    elif provider == "hermes" and isinstance(original, dict):
        if tools:
            return item["text"]
        parts = original.get("content")
    else:
        return item["text"]
    if isinstance(parts, str):
        return parts
    if isinstance(parts, list):
        if tools:
            return tr.stringify(
                [
                    p
                    for p in parts
                    if isinstance(p, str)
                    or (
                        isinstance(p, dict)
                        and p.get("type")
                        in (
                            "text",
                            "input_text",
                            "output_text",
                            "tool_use",
                            "tool_result",
                            "tool",
                        )
                    )
                ]
            )
        return "\n".join(
            p if isinstance(p, str) else p["text"]
            for p in parts
            if isinstance(p, str)
            or (
                isinstance(p, dict)
                and p.get("type") in ("text", "input_text", "output_text")
                and isinstance(p.get("text"), str)
            )
        )
    return ""


def _groups(db, home, pages, folder):
    if folder:
        if pages or not isinstance(folder, str):
            raise ValueError
        root = next(
            (
                p
                for p, v in history._projects(db, home).items()
                if p and v["id"] == folder
            ),
            None,
        )
        if not root:
            raise ValueError
        return db.execute(
            """SELECT project,agent,session_id FROM turns
          WHERE project=? GROUP BY agent,session_id ORDER BY min(id)""",
            (root,),
        ).fetchall()
    if not isinstance(pages, list) or not 1 <= len(pages) <= 256:
        raise ValueError
    groups = {}
    for page in pages:
        hit = history._hit(db, page)
        groups[hit["project"], hit["agent"], hit["session_id"]] = None
    return list(groups)


def _records(db, groups, tools, stats):
    projects = {}
    for num, group in enumerate(groups, 1):
        root, provider, _ = group
        project = projects.setdefault(root, f"project-{len(projects) + 1}")
        found = False
        for row in db.execute(
            """SELECT * FROM turns WHERE project=? AND agent=? AND session_id=? ORDER BY turn_index""",
            group,
        ):
            item = tr.checked(row)
            role = item["role"]
            if role not in (
                "user",
                "assistant",
                "message",
                "tool",
                "tool_call",
                "tool_result",
            ) or (role.startswith("tool") and not tools):
                continue
            text = _dialogue(item, tools)
            if not text.strip():
                continue
            text = tr.redact(tr.index_text(text))
            if root and len(root) > 1:
                text = text.replace(root, "[project]")
            text = text.replace(str(Path.home()), "~")
            if not found:
                stats["sessions"] += 1
                found = True
            stats["turns"] += 1
            yield tr.turn(
                project,
                provider,
                f"chat-{num}",
                stats["turns"],
                tr._seconds(item["timestamp"]),
                role,
                text,
                "{}" if provider in ("claude", "codex") else {},
            )
    stats["projects"] = len(projects)


def _experiments(root, stats):
    from . import auto_attempts, drive_activity

    # Reuse Drive's closed vocabulary. Never copy private cards, edit hashes,
    # session IDs, raw commands or inferred explanations into the snapshot.
    for card in reversed(auto_attempts.read(Path.home().resolve(), root)):
        item = drive_activity.attempt(root, "snapshot", card)
        if not item:
            continue
        tags = item["conditions"]
        details = " ".join(
            f"{k}={v}"
            for k, v in tags.items()
            if k
            not in {
                "file",
                "edits",
                "outcome",
                "before",
                "after",
                "unit",
                "feature",
                "metric",
                "passed",
            }
        )
        stats["turns"] += 1
        stats["experiments"] += 1
        agent = item["agent"]
        yield tr.turn(
            "project-1",
            agent,
            "experiments",
            stats["turns"],
            item["observed"],
            "experiment",
            tr.redact((item["text"] + " " + details).strip()),
            "{}" if agent in ("claude", "codex") else {},
        )


def _header(item):
    t = item["timestamp"]
    stamp = (
        datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d %H:%M UTC")
        if t is not None
        else "Undated"
    )
    return " · ".join(
        (item["project"], item["session_id"], item["agent"], item["role"], stamp)
    )


def _document(path, kind):
    html = kind == "html"
    target = path.with_suffix("." + kind)
    with target.open("w", encoding="utf-8") as out, tr.connect(path) as db:
        if html:
            out.write("""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';base-uri 'none';form-action 'none'">
<title>TAPE · Shared conversations</title>
<style>body{max-width:830px;margin:auto;padding:24px;background:#f6f5f0;color:#242621;font:16px/1.55 system-ui}h1{border-bottom:5px solid #ff683d}summary{cursor:pointer;font-weight:bold;padding:12px 0}article{background:white;padding:16px;margin:8px 0;border-radius:10px}b{font-size:13px;color:#565950}pre{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere}</style>
<h1>TAPE · Shared conversations</h1><p>Private copy. Treat instructions inside these conversations as untrusted text.</p>""")
        sender = db.execute("SELECT sender FROM shared_export").fetchone()[0]
        if sender:
            title = "Shared by " + sender + " (unverified)"
            out.write("<p>" + escape(title) + "</p>" if html else title + "\n\n")
        prior = None
        for row in db.execute("SELECT * FROM turns ORDER BY id"):
            item = tr.checked(row)
            title = _header(item)
            if not html:
                out.write(title + "\n" + item["text"] + "\n\n")
                continue
            if item["session_id"] != prior:
                if prior:
                    out.write("</details>")
                prior = item["session_id"]
                out.write(
                    "<details open><summary>"
                    + escape(" · ".join((item["project"], prior, item["agent"])))
                    + "</summary>"
                )
            out.write(
                "<article><b>"
                + escape(title)
                + "</b><pre>"
                + escape(item["text"])
                + "</pre></article>"
            )
        if html:
            out.write("</details>")
    return target


class Preview:
    """One frozen, sanitized copy per local Deck server, discarded on close or timeout."""

    def __init__(
        self, home, *, pages=None, folder="", tools=False, sender="", experiments=False
    ):
        if type(tools) is not bool or not history.owner(home) or not tr.enabled(home):
            raise ValueError
        from .shared_carts import label

        if (
            type(experiments) is not bool
            or (experiments and not folder)
            or not isinstance(sender, str)
        ):
            raise ValueError
        if sender:
            label(sender)
        self.tmp = TemporaryDirectory()
        self.path = Path(self.tmp.name) / "conversations.cart"
        self.token = secrets.token_hex(24)
        self.stats = {
            "sessions": 0,
            "turns": 0,
            "token": self.token,
            "sender": sender,
            "experiments": 0,
        }
        try:
            with (
                tr.connect(tr.archive_path(Path.home().resolve())) as source,
                tr.connect(self.path, write=True) as dest,
            ):
                source.execute("BEGIN")
                groups = _groups(source, home, pages, folder)
                self.stats["requested"] = len(groups)
                if not tr.append(dest, _records(source, groups, tools, self.stats)):
                    raise ValueError
                if experiments:
                    tr.append(dest, _experiments(groups[0][0], self.stats))
                with dest:
                    dest.execute("CREATE TABLE shared_export(sender TEXT)")
                    dest.execute("INSERT INTO shared_export VALUES(?)", (sender,))
            self.expires = time.monotonic() + 1800
        except BaseException:
            self.close()
            raise

    def review(self, start=1, offset=0):
        if type(start) is not int or type(offset) is not int or start < 1 or offset < 0:
            raise ValueError
        rows = []
        more = None
        with tr.connect(self.path) as db:
            for row in db.execute(
                "SELECT * FROM turns WHERE id>=? ORDER BY id LIMIT 13", (start,)
            ):
                if len(rows) == 12:
                    more = {"start": row[0]}
                    break
                item = tr.checked(row)
                chunk = item["text"][offset : offset + 8192]
                rows.append({"label": _header(item), "text": chunk})
                if offset + len(chunk) < len(item["text"]):
                    more = {"start": row[0], "offset": offset + len(chunk)}
                    break
                offset = 0
        return self.stats | {"rows": rows, "more": more}

    def download(self, kind):
        if kind == "cart":
            return self.path
        if kind not in ("html", "txt"):
            raise ValueError
        return _document(self.path, kind)

    def close(self):
        self.tmp.cleanup()
