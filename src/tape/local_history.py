"""Private session coverage and on-demand source review for the local Deck."""

import json
import re
import sqlite3
from collections import deque
from hashlib import sha256
from pathlib import Path

from . import (
    antigravity,
    catalog,
    feedback_queue,
    opencode_history,
    outcome_cues,
    review_links,
)
from .artifact_context import RecentArtifacts
from .auto_recall import _SENSITIVE
from .commit_context import BeforeCommit, BeforeListing, revision
from .folder_context import AfterFolder, FolderIndex
from .image_context import ImageTrail
from .label_context import AfterLabels, LabelIndex
from .peer import digest
from .review_quotes import candidate, paired_statements
from .session_reports import observations
from .source_time import dated_question, through
from .statements import _CONFIDENTIAL, _PRIVATE

LOGS = {"codex": ".codex/sessions", "claude": ".claude/projects"}
SUBJECT = "local.user"


def user_turn(text):
    """Only the count reaches the cursor. Never forward these rows to a tape."""
    if isinstance(text, str) and text.strip():
        return SUBJECT, {"text": text}
    return None


# These cues select private review candidates only. Never infer what was tested.
_OUTCOME = re.compile(
    r"(?i)\b(?:better|worse|improved|fixed|resolved|regressed|worked|unchanged|"
    r"faster|slower|smoother|worsened|no difference|same problem|still happens|"
    r"(?:it|that|this) still (?:seems|comes|happens|shows|looks|feels|is|does|appears)|"
    r"(?:i|we) (?:just )?(?:checked|verified|confirmed|retested|reproduced)|"
    r"(?:we|i) should (?:not|never)|(?:nasty|weird|terrible|awful|unacceptable)|"
    r"(?:looks?|looking|looked|feels?|felt|sounds?|seems?|worked|working) (?:really |much |pretty |so )?(?:good|bad|great|fine|perfect|well|wrong|off|right)|"
    r"i (?:can |could |still )?(?:see|saw|noticed?|heard|observed)|"
    r"(?:i was|i['’]?m) mistaken|scratch that|false alarm|take that back)\b"
)
_REQUEST = re.compile(
    r"(?i)^(?:please |can |could |would |should |how |what |why |make |try |let['’]?s |if |maybe )"
)


def local_message(row, agent):
    """Local review alone accepts captions. Ignore all image contents and tool blocks."""
    from .statements import message

    result = user_turn(message(row, agent))
    if result:
        return result
    codex = agent == "codex"
    key = "payload" if codex else "message"
    msg = row.get(key)
    if not isinstance(msg, dict) or msg.get("role", "user") != "user":
        return None
    blocks = msg.get("content")
    if not isinstance(blocks, list) or not all(isinstance(b, dict) for b in blocks):
        return None
    image = "input_image" if codex else "image"
    text = "input_text" if codex else "text"
    # Codex may wrap a pasted image in two path-bearing transport markers.
    # Strip only a complete image triple. Never read or follow the path.
    if codex and len(blocks) >= 3:
        clean = []
        i = 0
        while i < len(blocks):
            if (
                i + 2 < len(blocks)
                and blocks[i].get("type") == text
                and isinstance(marker := blocks[i].get("text"), str)
                and re.fullmatch(
                    r'<image name=\[Image #[0-9]+\] path="[^"<>\r\n]+">', marker
                )
                and blocks[i + 1].get("type") == image
                and blocks[i + 2].get("type") == text
                and blocks[i + 2].get("text") == "</image>"
            ):
                clean.append(blocks[i + 1])
                i += 3
            else:
                clean.append(blocks[i])
                i += 1
        blocks = clean
    captions = [b for b in blocks if b.get("type") == text]
    images = sum(b.get("type") == image for b in blocks)
    if not images or len(captions) != 1 or images + 1 != len(blocks):
        return None
    # Reuse role, sidechain and tool-result checks on a copy with the image removed.
    result = user_turn(message(row | {key: msg | {"content": captions}}, agent))
    if result:
        return SUBJECT, result[1] | {"images": images}
    return None


def feedback(text):
    for sentence in re.finditer(r"[^.!?\n]+([.!?\n]|$)", text):
        if (
            sentence[1] != "?"
            and not _REQUEST.search(sentence[0].strip())
            and _OUTCOME.search(sentence[0])
        ):
            return True
    return False


def final_reply(row, agent):
    """Only explicitly final assistant text. Never read reasoning or tool blocks."""
    if agent == "codex":
        msg = row.get("payload") or {}
        if (
            row.get("type") != "response_item"
            or msg.get("type") != "message"
            or msg.get("phase") != "final_answer"
        ):
            return None
        kind = "output_text"
    elif agent == "claude":
        msg = row.get("message") or {}
        if (
            row.get("type") != "assistant"
            or row.get("isSidechain")
            or row.get("isMeta")
            or msg.get("stop_reason") != "end_turn"
        ):
            return None
        kind = "text"
    else:
        return None
    if msg.get("role") != "assistant":
        return None
    blocks = msg.get("content")
    if not isinstance(blocks, list):
        return None
    text = "\n".join(
        b["text"]
        for b in blocks
        if isinstance(b, dict)
        and b.get("type") == kind
        and isinstance(b.get("text"), str)
    )
    if text.strip():
        return "local.assistant", {"text": text}
    return None


def excerpt(row, dialogue):
    raw = row["state"]["text"]
    text = raw.replace("\n", " ") if dialogue else raw
    if (
        len(text) > (1200 if dialogue else 450)
        or not text.isprintable()
        or _SENSITIVE.search(text)
        or _PRIVATE.search(text)
    ):
        return None
    user = row["subject"] == SUBJECT
    cue = candidate(raw) if user else None
    images = row["state"].get("images", 0)
    label = cue[0].split(".")[-1] if cue else None
    if user and not label:
        if feedback(raw):
            label = "feedback"
        elif images:
            label = "attachment"
    return {
        **({"images": images} if images else {}),
        "source": row["source"],
        "speaker": "user" if user else "assistant",
        "quote": raw,
        "label": label,
    }


def assistant_excerpt(row, query):
    """A single intact line for human review. Never relax user or approval filters."""
    if row["subject"] != "local.assistant":
        return None
    raw = row["state"]["text"]
    if (
        len(raw) > 65536
        or not raw.replace("\n", " ").isprintable()
        or _SENSITIVE.search(raw)
        or _CONFIDENTIAL.search(raw)
        or re.search(
            r"```|~~~|-----BEGIN|(?i:\b(?:authorization|cookie|credentials?|passwd)\b)",
            raw,
        )
    ):
        return None
    first = None
    for n, line in enumerate(raw.split("\n"), 1):
        if not (
            24 <= len(line) <= 450
            and line[0].isalpha()
            and line.endswith((".", "!", "?"))
        ):
            continue
        if any(c in line for c in "[]|="):
            continue
        entry = excerpt({**row, "state": {"text": line}}, True)
        if entry:
            entry["excerpt_line"] = n
            if query in line.casefold():
                return entry
            first = first or entry
    return first


def index(home, *, files_only=False):
    path = home / "cursor.json"
    if not path.is_file():
        return {}
    cursor = json.loads(path.read_bytes())
    result = cursor.get("sessions", {})
    if files_only:
        for key in cursor.get("database_sessions", []):
            result.pop(key, None)
    return result


def coverage(home, *, review=False):
    counts = {}
    for scopes in index(home).values():
        for scope, n in scopes.items():
            entry = counts.setdefault(scope, {"sessions": 0, "messages": 0})
            entry["sessions"] += 1
            entry["messages"] += n
    if review and counts:
        for scopes in (
            json.loads((home / "cursor.json").read_bytes()).get("review", {}).values()
        ):
            for scope, n in scopes.items():
                if scope in counts:
                    counts[scope]["review"] = counts[scope].get("review", 0) + n
    return counts


def _adjacent_replies(turns, i, direction):
    """Only complete, directly adjacent replies inside the same visible segment."""
    segment, entry = turns[i]
    if segment is None:
        return {}
    source = entry["source"]
    result = {}
    for side, delta in (("preceding", -1), ("reply", 1)):
        if direction not in ("adjacent", side) or not 0 <= i + delta < len(turns):
            continue
        block, reply = turns[i + delta]
        if (
            block != segment
            or not reply
            or reply["speaker"] != "assistant"
            or reply.get("excerpt_line")
        ):
            continue
        other = reply["source"]
        if any(source[k] != other[k] for k in ("session", "agent")):
            continue
        if 0 <= delta * (other["timestamp"] - source["timestamp"]) <= 900:
            result[side + "_turn"] = other["turn"]
    return result


def browse(
    home,
    scope,
    query="",
    offset=0,
    *,
    user=None,
    dialogue=False,
    review=False,
    cited=False,
    visual=False,
    selected=None,
    selected_session=None,
    review_check=None,
    outcome="",
    excerpts=False,
    prioritize=False,
    ranking="literal",
    recordings=False,
    as_of="",
):
    """Recheck scope against current source logs. No client-supplied paths."""
    user = Path.home() if user is None else user
    if selected_session is not None and (
        selected is None
        or not isinstance(selected_session, str)
        or not re.fullmatch("[a-f0-9]{64}", selected_session)
    ):
        raise ValueError("Session filter requires an exact message")
    revision_search = ranking in ("before_commit", "before_listing")
    direction = ranking.removeprefix("cue_") if isinstance(ranking, str) else ""
    use_replies = direction in ("reply", "preceding", "adjacent")
    if use_replies:
        if not dialogue:
            raise ValueError("Reply search requires dialogue")
        ranking = "cues" if ranking.startswith("cue_") else "turn"
    if (
        outcome not in ("", *outcome_cues.KINDS)
        or type(dialogue) is not bool
        or type(review) is not bool
        or type(cited) is not bool
        or type(visual) is not bool
        or type(recordings) is not bool
        or (recordings and not dialogue)
        or type(prioritize) is not bool
        or (prioritize and (not dialogue or selected is not None))
        or type(excerpts) is not bool
        or (excerpts and selected is not None)
        or ((visual or excerpts) and not dialogue)
        or not isinstance(scope, str)
        or not isinstance(query, str)
        or ranking
        not in (
            "literal",
            "turn",
            "pair",
            "linked",
            "cues",
            "before_commit",
            "before_listing",
            "after_folder",
            "after_labels",
        )
        or (
            (revision_search or ranking in ("after_folder", "after_labels"))
            and (not dialogue or recordings)
        )
        or (ranking == "cues" and not dialogue)
        or (
            ranking != "literal"
            and (
                (not query.strip() and not revision_search)
                or (selected is not None and ranking != "before_commit")
                or prioritize
            )
        )
        or len(query) > (128 if ranking == "literal" else 1200)
        or type(offset) is not int
        or offset < 0
    ):
        raise ValueError
    if ranking != "literal":
        query, inferred = dated_question(query)
        if inferred and as_of not in ("", inferred):
            raise ValueError("Conflicting source cutoffs")
        as_of = inferred or as_of
    visible_at = through(as_of) if as_of != "" else None
    if visible_at and (
        cited
        or recordings
        or selected is not None
        or revision_search
        or ranking == "after_folder"
    ):
        raise ValueError("Dated search only supports source messages")
    projects = catalog.projects(home)
    if scope not in projects:
        raise ValueError
    target = Path(projects[scope])
    recording_index = None
    if recordings:
        from .camera_followup import RecordingIndex

        recording_index = RecordingIndex(home, scope)
    labels = None
    if ranking == "after_labels":
        project_links = review_links.for_project(home, target)
        names = project_links.labels() if project_links else set()
        path = home / "history-labels.json"
        if path.is_file() and not path.is_symlink():
            settings = json.loads(path.read_bytes())
            if not isinstance(settings, dict):
                raise ValueError
            custom = settings.get(scope, [])
            if (
                not isinstance(custom, list)
                or len(custom) > 256
                or any(not isinstance(v, str) or not v.isprintable() for v in custom)
            ):
                raise ValueError
            names.update(custom)
        labels = LabelIndex(names, query)
    links = None if visible_at or labels else review_links.for_project(home, target)
    keys = {key for key, scopes in index(home).items() if scope in scopes}
    query_text = query
    query = query.strip().casefold()
    rows = []
    hidden = 0
    found = 0
    # None disables the terminal scan. A blank prefix requests all reports.
    prefix = None
    if revision_search:
        prefix = revision(query) if query.strip() else ""
    discover = prefix == ""
    folders = (
        FolderIndex(home, target, links, query) if ranking == "after_folder" else None
    )
    for stream, images, recent in _streams(
        home,
        scope,
        user,
        keys,
        target,
        dialogue,
        links,
        excerpts,
        recording_index,
        prefix,
        folders,
        labels=labels,
        listing=ranking == "before_listing",
        session=selected_session,
    ):
        try:
            hits = []
            seen = False
            turns = []
            user_turns = []
            for row in stream:
                if recent:
                    if visible_at and not visible_at(row["source"]["timestamp"]):
                        recent.annotate(None)
                    else:
                        recent.observe(row)
                if row["subject"] not in (SUBJECT, "local.assistant"):
                    continue
                seen |= row["subject"] == SUBJECT
                if visible_at and not visible_at(row["source"]["timestamp"]):
                    # Preserve a boundary if the log's clock moves backwards.
                    turns.append((None, None))
                    user_turns.append((None, None))
                    continue
                entry = excerpt(row, dialogue)
                if excerpts and not entry:
                    entry = assistant_excerpt(row, query)
                if (
                    entry
                    and entry["speaker"] == "user"
                    and (cues := outcome_cues.evidence(entry["quote"]))
                ):
                    entry["outcome_cues"] = cues
                if entry and "image_context" in row:
                    entry["image_context"] = row["image_context"]
                    entry["previews"] = images.previews()
                if entry and row.get("attachment_refs"):
                    entry["previews"] = row["attachment_refs"] + entry.get(
                        "previews", []
                    )
                if (
                    (prioritize or discover)
                    and entry
                    and (reasons := feedback_queue.signals(entry))
                ):
                    entry["review_reasons"] = reasons
                if links and entry:
                    links.enrich(entry, row.get("line_digest"), assistant=excerpts)
                if recent and (
                    row["subject"] == SUBJECT
                    or (
                        prefix is not None
                        and (entry is None or entry.get("excerpt_line"))
                    )
                ):
                    recent.annotate(entry if row["subject"] == SUBJECT else None)
                if not entry:
                    hidden += 1
                turns.append((row["state"].get("segment"), entry))
                if dialogue and row["subject"] == SUBJECT:
                    user_turns.append(turns[-1])
            pairs = paired_statements(user_turns)
            if review_check is not None:
                review_check.observe(user_turns, pairs)
            context = (
                feedback_queue.context_before(user_turns)
                if ranking == "cues" or (selected is not None and dialogue)
                else {}
            )
            for i, (segment, entry) in enumerate(turns):
                if entry is None:
                    continue
                if labels and not entry.get("after_labels"):
                    continue
                if folders and not entry.get("after_folder"):
                    continue
                if prefix is not None and not entry.get(ranking):
                    continue
                if recordings and not entry.get("recording_leads"):
                    continue
                if ranking != "literal":
                    if entry["speaker"] != "user":
                        continue
                elif not review_links.matches(entry, query):
                    continue
                if ranking == "cues":
                    reasons = feedback_queue.signals(entry)
                    if not reasons and not entry["label"]:
                        continue
                    entry = {
                        **entry,
                        "review_reasons": reasons or [entry["label"] + " wording"],
                    }
                if prioritize and not entry.get("review_reasons"):
                    continue
                if outcome and outcome not in entry.get("outcome_cues", {}):
                    continue
                if visual and not entry.get("image_context"):
                    continue
                if entry["speaker"] == "user":
                    entry["review_key"] = digest(
                        [scope, entry["source"], entry["quote"]]
                    )
                if selected is not None and entry.get("review_key") != selected:
                    continue
                if cited and not entry.get("cited_by"):
                    continue
                if review and not entry["label"]:
                    continue
                if dialogue:
                    neighbors = [
                        v
                        for j, (block, v) in enumerate(
                            turns[max(0, i - 1) : i + 2], max(0, i - 1)
                        )
                        if j != i and block == segment and v is not None
                    ]
                    hit = {**entry, "neighbors": neighbors}
                    if use_replies:
                        hit.update(_adjacent_replies(turns, i, direction))
                    if earlier := context.get(entry["source"]["turn"], []):
                        hit["prior_user"] = [
                            {
                                **r,
                                "review_key": digest([scope, r["source"], r["quote"]]),
                            }
                            for r in earlier
                        ]
                    if related := pairs.get(entry["source"]["turn"]):
                        hit["opposite_statements"] = related
                        hit["neighbors"] = [
                            r
                            for r in neighbors
                            if not any(
                                r["source"] == pair["source"] for pair in related
                            )
                        ]
                    if links and (prior := review_links.previous_citation(turns, i)):
                        hit["previous_citation"] = prior
                    hits.append(hit)
                else:
                    hits.append(entry)
            rows.extend(hits)
            found += int(seen)
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    rows.sort(
        key=lambda r: (
            feedback_queue.priority(r.get("review_reasons", ()))
            if prioritize or discover
            else (),
            r["source"]["timestamp"],
            r["source"]["session"],
            r["source"]["turn"],
        ),
        reverse=True,
    )
    if labels:
        rows.sort(
            key=lambda r: (
                -len(r["after_labels"]["matched"]),
                r["after_labels"]["other_labels"],
                r["after_labels"]["seconds"],
            )
        )
    if not revision_search and ranking not in (
        "literal",
        "after_folder",
        "after_labels",
    ):
        from .conversation_search import search, with_replies

        rows.reverse()  # Chronological order for recency and score ties.
        docs = [
            (
                r["source"]["session"],
                feedback_queue.contextual_text(r) if ranking == "cues" else r["quote"],
            )
            for r in rows
        ]
        ranked = search(
            docs,
            query,
            method="turn" if ranking in ("linked", "cues") else ranking,
            limit=None,
            timestamps=[r["source"]["timestamp"] for r in rows],
        )
        if use_replies:
            expanded = []
            for (session, text), r in zip(docs, rows):
                reply = " ".join(
                    n["quote"]
                    for n in r["neighbors"]
                    if n["source"]["turn"]
                    in (r.get("preceding_turn"), r.get("reply_turn"))
                )
                expanded.append((session, text + " " + reply))
            extended = search(expanded, query, limit=None)
            for i in set(extended) - set(ranked):
                rows[i]["reply_only"] = True
            ranked = with_replies(ranked, extended)
        if ranking == "linked" and links:
            # Only direct, line-digest-verified citations. Neither adjacent
            # quotes nor mentions of a label establish a source connection.
            finding_ids = links.related_findings(query)
            direct = []
            for i in range(len(rows) - 1, -1, -1):
                linked = [
                    card["id"]
                    for card in rows[i].get("cited_by", [])
                    if card["id"] in finding_ids
                ]
                if linked:
                    rows[i]["via_finding"] = linked
                    direct.append(i)
            ranked = list(dict.fromkeys(direct + ranked))
        rows = [rows[i] for i in ranked]
    return {
        **({"as_of": as_of, "query": query_text} if visible_at else {}),
        "sessions": found,
        "has_archive": links is not None,
        "unavailable": len(keys) - found,
        "hidden": hidden,
        "total": len(rows),
        "rows": rows[offset : offset + 20],
    }


def review_message(home, scope, key, *, session=None, user=None):
    """Resolve a private search hit uniquely before showing current project context."""
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("Invalid message key")
    page = browse(
        home, scope, dialogue=True, selected=key, selected_session=session, user=user
    )
    if page["total"] != 1:
        raise ValueError("Missing, changed or ambiguous message")
    page = {"total": 1, "rows": page["rows"]}
    # The recording search filters out ordinary messages. Keep the unfiltered
    # match and its artifact context even if the camera directory is offline.
    if (home / "camera-watch.json").is_file():
        from . import camera_watch

        try:
            if scope in camera_watch.folders(home):
                nearby = browse(
                    home,
                    scope,
                    dialogue=True,
                    selected=key,
                    selected_session=session,
                    user=user,
                    recordings=True,
                )
                if nearby["total"] == 1:
                    hit = nearby["rows"][0]
                    for name in ("recording_leads", "recording_conflicts"):
                        if name in hit:
                            page["rows"][0][name] = hit[name]
        except camera_watch.ERRORS:
            page["recordings_unavailable"] = True
    return page


def _streams(
    home,
    scope,
    user,
    keys,
    target,
    dialogue,
    links,
    excerpts,
    recording_index,
    prefix,
    folders,
    *,
    session=None,
    labels=None,
    listing=False,
):
    for agent, path, key in _paths(user, keys):
        if session is not None and sha256(path.stem.encode()).hexdigest() != session:
            continue
        images = ImageTrail(binding=key) if dialogue else None
        recent = (
            RecentArtifacts(links.artifacts)
            if dialogue and links and links.artifacts.paths
            else None
        )
        if recording_index is not None:
            from .camera_followup import Followups

            recent = Followups(recording_index)
        if folders:
            recent = AfterFolder(folders)
        if labels:
            recent = AfterLabels(labels)
        if prefix is not None:
            recent = BeforeListing(prefix) if listing else BeforeCommit(prefix)
        stream = observations(
            path,
            agent,
            target,
            local_review=True,
            dialogue=dialogue,
            image_context=images,
            review_hash=links is not None
            or recording_index is not None
            or (prefix is not None and not listing),
            artifact_index=recent
            if prefix is not None
            else recent.index
            if recent
            else None,
        )
        yield stream, images, recent
    for _, _, rows in antigravity.indexed(user, {scope: str(target)}, keys, home=home):
        if session in (None, rows[0]["source"]["session"]):
            yield rows, None, None
    try:
        for key, rows in opencode_history.sessions(
            user / opencode_history.DB, target, dialogue=dialogue, excerpts=excerpts
        ):
            if key in keys and session in (None, key):
                yield rows, None, None
    except (OSError, ValueError, sqlite3.Error):
        # Missing or incompatible database sessions are counted as unavailable.
        return


def _paths(user, keys):
    for agent, folder in LOGS.items():
        root = user / folder
        if root.is_symlink() or not root.is_dir():
            continue
        for path in root.rglob("*.jsonl"):
            key = digest([agent, str(path)])
            if (
                key not in keys
                or path.is_symlink()
                or not path.is_file()
                or path.resolve() != root.resolve() / path.relative_to(root)
            ):
                continue
            yield agent, path, key


def preview(home, scope, key, image, session, *, user=None):
    """Reopen the original scoped log and match both the visible message and paired image."""

    if not all(
        isinstance(s, str) and re.fullmatch("[0-9a-f]{64}", s)
        for s in (key, image, session)
    ):
        raise ValueError
    projects = catalog.projects(home)
    if not isinstance(scope, str) or scope not in projects:
        raise ValueError
    keys = {k for k, v in index(home).items() if scope in v}
    for agent, path, binding in _paths(user or Path.home(), keys):
        if sha256(path.stem.encode()).hexdigest() != session:
            continue
        images = ImageTrail(request=image, binding=binding)
        for row in observations(
            path,
            agent,
            Path(projects[scope]),
            local_review=True,
            dialogue=True,
            image_context=images,
        ):
            if "image_context" not in row and not row.get("attachment_refs"):
                continue
            entry = excerpt(row, True)
            if entry and digest([scope, entry["source"], entry["quote"]]) == key:
                return images.render(row.get("attachment_refs", ()))
    raise ValueError


def through_message(home, scope, session, key, *, user=None):
    """Reopen an exact local user turn and preceding visible dialogue in source order."""
    if not all(
        isinstance(s, str) and re.fullmatch("[0-9a-f]{64}", s) for s in (session, key)
    ):
        raise ValueError
    projects = catalog.projects(home)
    if not isinstance(scope, str) or scope not in projects:
        raise ValueError
    keys = {k for k, v in index(home).items() if scope in v}
    match = None
    for stream, _, _ in _streams(
        home,
        scope,
        user or Path.home(),
        keys,
        Path(projects[scope]),
        True,
        None,
        False,
        None,
        None,
        None,
        session=session,
    ):
        window = deque(maxlen=20)
        segment = None
        for row in stream:
            if row["subject"] not in (SUBJECT, "local.assistant"):
                continue
            entry = excerpt(row, True)
            block = row["state"].get("segment")
            if (
                not entry
                or block is None
                or block != segment
                or (
                    window
                    and window[-1]["source"]["timestamp"] > entry["source"]["timestamp"]
                )
            ):
                window.clear()
            segment = block
            if not entry:
                continue
            window.append(entry)
            if (
                entry["speaker"] == "user"
                and digest([scope, entry["source"], entry["quote"]]) == key
            ):
                if match is not None:
                    raise ValueError("Ambiguous session")
                match = list(window)
                break
    if match is None:
        raise ValueError("Missing or changed message")
    return {"rows": match}
