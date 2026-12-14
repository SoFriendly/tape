"""Project-local projections and bounded, source-cited subscription reads."""

import json
import re
import time
from pathlib import Path

from . import auto_attempts as aa
from . import catalog, drive_recall, experiment, machines, transcripts
from .drive_stream import Node, digest, head, require

FINDING_TYPES = ("statement", "observation", "hypothesis", "decision")


def basis(event):
    """A contributor can describe their evidence but cannot certify it."""
    if event["kind"] == "finding":
        label = event["conditions"].get("basis")
        return label if label in FINDING_TYPES else "statement"
    return {
        "check": "reported_check",
        "attempt": "reported_attempt",
        "turn": "conversation",
    }[event["kind"]]


OUTCOMES = {
    "reverted": "An edit was reversed",
    "failed_check": "A check failed after an edit",
    "rejected": "An edit received negative feedback",
}


def _observations(node, p):
    root = p["root"]
    previous = {}
    reports = {}
    for row in machines.local_rows(node.home, p["scope"]):
        source = row["source"]
        state = row["state"]
        if state.get("self_reported"):
            continue
        text = f"{row['subject']} {state['result']}"
        for field in ("tests", "passed"):
            if field in state:
                text += f" · {state[field]} {field}"
        links = {}
        if row["subject"] == "pytest" and source["timestamp"] >= p["started"]:
            key = source["agent"], source["session"]
            if key in previous and state["result"] == "failed":
                links["previous_check"] = node.source_id(
                    p["id"], ["check", previous[key]]
                )
            previous[key] = source
            if state["result"] == "failed":
                identity = (source["agent"], source["timestamp"], source["turn"])
                # Ambiguous tool results must not be attributed to an edit.
                reports[identity] = source if identity not in reports else None
        yield {
            "conditions": links,
            "kind": "check",
            "source": ["check", source],
            "agent": source["agent"],
            "text": text,
            "observed": source["timestamp"],
        }
    failures = {}
    for card in reversed(aa.read(Path.home().resolve(), root)):
        if card["timestamp"] < p["started"]:
            continue
        evidence = card["evidence"]
        if card["outcome"] in ("passed_check", "improved"):
            edit_time = evidence.get("edit_time", 0)
            baseline = (
                evidence.get("baseline_time", 0)
                if card["outcome"] == "improved"
                else edit_time
            )
            if not p["started"] <= baseline <= edit_time <= card["timestamp"]:
                continue
        projection = attempt(root, p["id"], card)
        if not projection:
            continue
        tags = projection["conditions"]
        edit = evidence.get("edit_turn")
        if type(edit) is int and edit < evidence["turn"]:
            key = (evidence["session"], edit, card["agent"], tags["file"])
            if card["outcome"] == "failed_check" and evidence["kind"] == "check":
                failures[key] = (evidence["turn"], projection["source"])
                report = reports.get(
                    (card["agent"], card["timestamp"], evidence["turn"])
                )
                if report and len(tags) < 12:
                    tags["check_source"] = node.source_id(p["id"], ["check", report])
            elif card["outcome"] == "reverted" and key in failures:
                turn, source = failures[key]
                if turn < evidence["turn"]:
                    tags["failed_source"] = node.source_id(p["id"], source)
        yield projection


def fingerprint(stream, file, key):
    return digest(["change-v1", stream, file, key])[:32]


def attempt(root, stream, card):
    # Only derived, allowlisted signals. Never forward a draft, its free text,
    # original change hashes, paths outside the project or raw session identifiers.
    outcome = card["outcome"]
    if outcome not in OUTCOMES and outcome not in ("improved", "passed_check"):
        return
    file = aa.filename(root, card["touched_files"][0])
    if not file:
        return
    c = card["conditions"]
    tags = aa.conditions(" ".join(f"{k}={v}" for k, v in c.items()))
    tags.update(file=file, outcome=outcome)
    if outcome == "reverted":
        marks = [
            fingerprint(stream, file, k)
            for k in card.get("changes", {}).get(file, [])[:64]
        ]
        if marks:
            tags["edits"] = ".".join(marks)
    if sha := aa.revision(card["git_sha"]):
        tags["revision"] = sha
    e = card["evidence"]
    result = card.get("result", {})
    if outcome == "improved":
        # Leave room for all condition tags in the 12-field wire format.
        if len(tags) + 5 > 12:
            result = {k: v for k, v in result.items() if k != "feature"}
        summary = experiment.improvement(result)
        if not summary:
            return
        tags.update({k: result[k] for k in ("metric", "before", "after", "unit")})
        if " after enabling " in summary:
            tags["feature"] = result["feature"]
        text = f"Benchmark in {file}: {summary}. Single comparison, cause unverified."
    elif outcome == "passed_check":
        count = result.get("passed")
        if not isinstance(count, str) or not re.fullmatch("[1-9][0-9]{0,5}", count):
            return
        tags["passed"] = count
        text = (
            f"After editing {file}, pytest reported {count} passed. Coverage unknown."
        )
    else:
        text = OUTCOMES[outcome] + " in " + file + ". Cause unverified."
    feedback = card.get("feedback", {}).get("quote", "")
    if aa.OBSERVATION.fullmatch(feedback):
        text += " User reported " + feedback.lower() + "."
    return {
        "kind": "attempt",
        "source": ["attempt", e["session"], e["turn"], outcome, file],
        "agent": card["agent"],
        "text": text,
        "observed": card["timestamp"],
        "conditions": tags,
    }


def _turns(node, p, position):
    from .drive_dialogue import dialogue

    if not transcripts.enabled(node.home):
        return
    user = Path.home().resolve()
    path = transcripts.archive_path(user)
    if not path.exists():
        return
    with transcripts.connect(path) as db:
        for row in db.execute(
            """SELECT t.* FROM turns t JOIN turn_times d ON t.id=d.turn_id
           WHERE t.project=? AND t.id>=? AND d.observed>=? AND d.observed<=? AND d.role IN ('user','assistant','message','tool','tool_call','tool_result')
           ORDER BY t.id LIMIT 128""",
            (p["root"], position[0], p["started"], time.time()),
        ):
            if position == [row[0], row[5]]:
                continue
            position[:] = [row[0], row[5]]
            item = transcripts.checked(row)
            text = transcripts.redact(transcripts.index_text(dialogue(item)))
            text = text.replace(p["root"], "[project]").replace(str(user), "~")
            if not text.strip():
                continue
            group = node.source_id(p["id"], ["session", row[2], row[3]])
            # Redact before splitting so that a credential cannot span chunks.
            for offset in range(0, len(text), 4800):
                chunk = text[offset : offset + 4800]
                if chunk.strip():
                    yield {
                        "kind": "turn",
                        "source": ["page", row[5], offset],
                        "agent": item["agent"],
                        "text": chunk,
                        "observed": transcripts._seconds(item["timestamp"]),
                        "conditions": {
                            "role": item["role"],
                            "session": group,
                            "index": str(item["turn_index"]),
                            "part": str(offset // 4800),
                        },
                    }


def collect(node, stream):
    with node.db() as db:
        p = node.profile(db, stream)
        if not p["writable"] or p["mode"] == "curated":
            return 0
        previous = db.execute(
            "SELECT role_id,checksum FROM progress WHERE stream=?", (stream,)
        ).fetchone()
    position = list(previous) if previous else [0, ""]
    rows = list(_observations(node, p))

    if p["mode"] == "conversation":
        rows.extend(_turns(node, p, position))
    now = time.time()
    pending = {}
    with node.db() as db:
        for row in rows:
            if not p["started"] <= row["observed"] <= now:
                continue
            key = node.source_id(stream, row["source"])
            if not db.execute(
                "SELECT 1 FROM sources WHERE stream=? AND source=?", (stream, key)
            ).fetchone():
                pending[key] = row
    created = 0
    for row in sorted(pending.values(), key=lambda r: r["observed"]):
        node.publish(stream, capture_started=p["started"], **row)
        created += 1
    if position[0] and (not previous or list(previous) != position):
        with node.db(True) as db:
            require(node.profile(db, stream)["started"] == p["started"])
            db.execute(
                "INSERT OR REPLACE INTO progress VALUES(?,?,?)", (stream, *position)
            )
    return created


def timeline(node, stream, *, after=0, limit=20, query="", as_of=None):
    """Sequence is publisher order. Observed times are contributor claims."""
    require(
        type(after) is int and after >= 0 and type(limit) is int and 1 <= limit <= 50
    )
    require(
        isinstance(query, str)
        and len(query) <= 256
        and (as_of is None or type(as_of) is int and as_of >= 0)
    )
    with node.db() as db:
        db.execute("BEGIN")
        profile = node.profile(db, stream)
        cutoff = head(db, stream)[0]
        if as_of is not None:
            cutoff = min(cutoff, as_of)
        result = []
        for row in db.execute(
            "SELECT seq,event,body FROM journal WHERE stream=? AND seq>? AND seq<=? ORDER BY seq",
            (stream, after, cutoff),
        ):
            event = json.loads(row[2])["event"]
            event["conditions"].pop("edits", None)
            if (
                query.casefold()
                not in (
                    event["text"] + " " + json.dumps(event["conditions"])
                ).casefold()
            ):
                continue
            item = {k: v for k, v in event.items() if k != "signature"}
            prior = None
            if event["supersedes"]:
                prior = db.execute(
                    "SELECT seq FROM journal WHERE stream=? AND event=? AND seq<?",
                    (stream, event["supersedes"], row[0]),
                ).fetchone()[0]
            item.update(
                sequence=row[0],
                id=row[1],
                basis=basis(event),
                supersedes_sequence=prior,
                superseded_by=[],
            )
            result.append(item)
            if len(result) == limit:
                break
        refs = {i["id"]: i for i in result}
        if refs:
            for r in db.execute(
                "SELECT seq,body FROM journal WHERE stream=? AND seq>? AND seq<=?",
                (stream, result[0]["sequence"], cutoff),
            ):
                ref = json.loads(r[1])["event"]["supersedes"]
                if ref in refs:
                    refs[ref]["superseded_by"].append(r[0])
        return {
            "stream": stream,
            "scope": profile["scope"],
            "as_of": cutoff,
            "events": result,
            "next": result[-1]["sequence"]
            if len(result) == limit and result[-1]["sequence"] < cutoff
            else None,
        }


def _thread(node, stream, sequence, cutoff):
    """Pin a timeline head and follow only explicit supersession edges."""
    require(type(sequence) is int and sequence > 0)
    events = []
    for _ in range(12):
        page = timeline(node, stream, after=sequence - 1, limit=1, as_of=cutoff)
        cutoff = page["as_of"]
        require(len(page["events"]) == 1)
        item = page["events"][0]
        require(item["kind"] == "finding" and item["sequence"] == sequence)
        row = {
            k: item[k]
            for k in (
                "sequence",
                "basis",
                "observed",
                "conditions",
                "supersedes_sequence",
                "superseded_by",
            )
        }
        row["author"] = item["author"][:12]
        row["text"] = item["text"][:512]
        row["truncated"] = len(item["text"]) > 512
        events.append(row)
        sequence = item["supersedes_sequence"]
        if sequence is None:
            break
    return {"stream": stream, "as_of": cutoff, "events": events, "earlier": sequence}


def read(home, scope, stream="", *, thread=None, **args):
    require((home / "subscriptions" / "streams.sqlite").is_file())
    node = Node(home)
    with node.db() as db:
        if stream:
            require(node.profile(db, stream)["scope"] == scope)
        else:
            rows = db.execute(
                "SELECT id,label,mode,host FROM streams WHERE scope=? AND active=1",
                (scope,),
            )
            streams = []
            for r in rows:
                try:
                    node.profile(db, r[0])
                except (KeyError, ValueError, OSError):
                    continue
                streams.append(dict(r))
            return {"streams": streams}
    if thread is not None:
        require(not args.get("query") and not args.get("after"))
        return _thread(node, stream, thread, args.get("as_of"))
    return timeline(node, stream, **args)


def _checkout(folder, roots):
    """Resolve only within the closest registered checkout, never across Git boundaries."""
    if not folder.is_absolute() or ".." in folder.parts:
        return
    parents = (folder, *folder.parents)
    root = next((path for path in parents if str(path) in roots), None)
    if root is None:
        return
    path = root
    for part in folder.relative_to(root).parts:
        path = path / part
        marker = path / ".git"
        if part.startswith(".") or path.is_symlink() or not path.is_dir():
            return
        if marker.exists() or marker.is_symlink():
            return
    return str(root)


def proposed(root, event, *, roots=None):
    if event.get("hook_event_name") != "PreToolUse":
        return {}
    args = event.get("tool_input", {})
    name = event.get("tool_name")
    if not isinstance(args, dict):
        return {}
    if name == "Edit":
        edits = [
            (args.get("file_path"), args.get("old_string"), args.get("new_string"))
        ]
    elif name == "apply_patch":
        edits = aa.patch_edits(aa.hook_patch(args))
    else:
        return {}
    changes = {}
    for file, old, new in edits:
        if roots is not None:
            if not isinstance(file, str) or not file:
                continue
            target = Path(event["cwd"]) / file
            if _checkout(target.parent, roots) != root or target.is_symlink():
                continue
            file = str(target.relative_to(root))
        if f := aa.filename(root, file):
            changes.setdefault(f, set()).update(aa.change_keys(old, new))
    return changes


def repeats(stream, tags, changes):
    file = tags.get("file")
    signatures = set(tags.get("edits", "").split("."))
    return tags.get("outcome") == "reverted" and any(
        fingerprint(stream, file, k) in signatures for k in changes.get(file, ())
    )


def _prior_failure(db, stream, item, seq):
    """Only cite a still-current failure for the same contributor and edit."""
    tags = item["conditions"]
    source = tags.get("failed_source")
    if not source or tags.get("outcome") != "reverted":
        return
    retired = set()
    for row in db.execute(
        "SELECT seq,event,body FROM journal WHERE stream=? ORDER BY seq DESC LIMIT 250",
        (stream,),
    ):
        other = json.loads(row["body"])["event"]
        retired.add(other["supersedes"])
        if (
            row["seq"] < seq
            and row["event"] not in retired
            and other["source"] == source
            and other["kind"] == "attempt"
            and other["author"] == item["author"]
            and other["agent"] == item["agent"]
            and other["conditions"].get("file") == tags["file"]
            and other["conditions"].get("outcome") == "failed_check"
            and other["observed"] <= item["observed"]
        ):
            return row["seq"]


def _first_delivery(node, stream, seq, session, now):
    if not isinstance(session, str) or not session or len(session) > 512:
        return True
    token = node.source_id(stream, ["hook", session, seq])
    with node.db(True) as db:
        node.profile(db, stream)
        db.execute("DELETE FROM delivered WHERE created < ?", (now - 90 * 86400,))
        return (
            db.execute(
                "INSERT OR IGNORE INTO delivered VALUES(?,?)", (token, now)
            ).rowcount
            == 1
        )


def prompt_note(home, event, *, deliver=False):
    """Match explicit performance requests, tagged files or repeated edits without peer prose."""
    if not (home / "subscriptions" / "streams.sqlite").is_file():
        return
    text = event.get("prompt", "")
    if not isinstance(text, str) or len(text) > 1800:
        return
    cwd = event.get("cwd")
    if not isinstance(cwd, str):
        return
    projects = catalog.projects(home)
    roots = set(projects.values())
    root = cwd
    changes = {}
    if event.get("hook_event_name") == "PreToolUse":
        root = _checkout(Path(cwd), roots)
        if not root or not Path(cwd).is_dir():
            return
        changes = proposed(root, event, roots=roots)
        if not changes:
            return
    if event.get("hook_event_name") == "UserPromptSubmit" and drive_recall.eligible(
        text
    ):
        scopes = [k for k, v in projects.items() if root == v]
        if len(scopes) == 1:
            node = Node(home)
            now = time.time()
            if hit := drive_recall.history(node, scopes[0], root, text, now):
                stream, seq, note = hit
                if not deliver or _first_delivery(
                    node, stream, seq, event.get("session_id"), now
                ):
                    return note
                return
    conditions = aa.conditions(text)
    metric = experiment.requested_metric(text) if not changes else None
    if (
        not changes
        and not metric
        and (
            not conditions
            or not re.search(
                r"(?i)\b(try|edit|change|retry|modify|update|implement|fix)\b", text
            )
        )
    ):
        return
    scopes = [k for k, v in projects.items() if root == v]
    if len(scopes) != 1:
        return
    node = Node(home)
    now = time.time()
    with node.db() as db:
        for profile in db.execute(
            "SELECT id FROM streams WHERE scope=? AND active=1", (scopes[0],)
        ):
            stream = profile[0]
            try:
                p = node.profile(db, stream)
            except (KeyError, ValueError, OSError):
                continue
            if p["root"] != root or p["mode"] == "curated":
                continue
            retired = set()
            later = {}
            for seq, body in db.execute(
                "SELECT seq,body FROM journal WHERE stream=? ORDER BY seq DESC LIMIT 250",
                (stream,),
            ):
                item = json.loads(body)["event"]
                retired.add(item["supersedes"])
                if (
                    item["author"] == node.device
                    or item["kind"] != "attempt"
                    or digest(item) in retired
                ):
                    continue
                tags = item["conditions"]
                file = aa.filename(p["root"], tags.get("file"))
                if metric:
                    if not file or not 0 <= now - item["observed"] <= 90 * 86400:
                        continue
                    key = (item["author"], file)
                    outcome = tags.get("outcome")
                    if outcome != "improved":
                        if outcome in OUTCOMES:
                            later.setdefault(key, (outcome, seq, item["observed"]))
                        continue
                    if tags.get("metric") != metric or not (
                        summary := experiment.improvement(tags)
                    ):
                        continue
                    # Keep the evidence historical. Never echo a peer's free-form text.
                    status = ""
                    if key in later and later[key][2] >= item["observed"]:
                        change, number, _ = later[key]
                        status = f" Later on the same file: {OUTCOMES[change].lower()} (#{number})."
                    warning = (
                        f"[TAPE Drive] Contributor {item['author'][:12]} reported {summary}."
                        f"{status} Single comparison, current status unknown. Source {stream[:12]} #{seq}."
                    )
                    break
                if changes:
                    if not repeats(stream, tags, changes):
                        continue
                elif not file or file not in {
                    token.rstrip(".") for token in re.findall(r"[\w./-]+", text)
                }:
                    continue
                outcome = tags.get("outcome")
                if (
                    outcome not in OUTCOMES
                    or not 0 <= now - item["observed"] <= 90 * 86400
                ):
                    continue
                if not conditions.items() <= tags.items():
                    continue
                match = (
                    "a matching edit"
                    if changes
                    else "the named file with matching tags"
                )
                report = f"{OUTCOMES[outcome].lower()} on {match}."
                if changes and (failure := _prior_failure(db, stream, item, seq)):
                    report = f"A matching edit was tried. A check failed (#{failure}), then the edit was reverted."
                warning = f"[TAPE Drive] Contributor report: {report} Cause and current revision unverified. Source {stream[:12]} #{seq}, contributor {item['author'][:12]}."
                break
            else:
                continue
            break
        else:
            return
    # Close the read transaction before claiming delivery. Never consume
    # a warning from a Deck preview or fall back to an older duplicate.
    if not deliver or _first_delivery(node, stream, seq, event.get("session_id"), now):
        return warning
