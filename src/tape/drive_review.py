"""Owner-written public summaries from local Deck. No signing, upload or agent grant."""

import re
import secrets

from . import local_history
from .peer import digest
from .review import _VERSION, Findings, _validate, archive_bytes
from .statements import _PRIVATE


def prepare(home, *, scope, key, audience, subject, field, summary):
    """Recheck the user statement and linked corrections on every preview and download."""
    if not all(
        isinstance(x, str) and x.strip() == x and x
        for x in (scope, key, audience, subject, field, summary)
    ):
        raise ValueError
    if (
        not re.fullmatch("[a-f0-9]{64}", key)
        or len(summary) > 450
        or any(_PRIVATE.search(x) for x in (subject, field))
        or _PRIVATE.search(
            re.sub(r"(?i)\b(?:sdk|commit) [a-f0-9]{7,12}\b", "revision", summary)
        )
    ):
        raise ValueError
    if subject.startswith("statement."):
        raise ValueError
    hits = local_history.browse(home, scope, dialogue=True, selected=key)
    if hits["total"] != 1:
        raise ValueError
    hit = hits["rows"][0]
    sources = sorted(
        [
            {"quote": hit["quote"], "source": hit["source"]},
            *hit.get("opposite_statements", []),
        ],
        key=lambda v: v["source"]["turn"],
    )
    for source in sources:
        if source["quote"].strip().casefold() in summary.casefold():
            raise ValueError("Write a separate summary")
    row = {
        "format": _VERSION,
        "audience": audience,
        "subject": subject,
        "field": field,
        "value": summary,
        "observed": sources[-1]["source"]["timestamp"],
    }
    _validate(row, audience)
    # Ensure the advertised lookup works with the consumer's actual tokenizer.
    question = f"What is the {subject} {field}?".replace("_", " ")
    if not Findings([row], None).evidence(question):
        raise ValueError
    card = {"finding": row, "private_sources": sources, "question": question}
    return {**card, "approval": digest(["deck-drive-v1", scope, key, card])}


def download(home, *, approval, **request):
    if not isinstance(approval, str) or not re.fullmatch("[a-f0-9]{64}", approval):
        raise ValueError
    card = prepare(home, **request)
    if not secrets.compare_digest(card["approval"], approval):
        raise ValueError
    return archive_bytes([card["finding"]], request["audience"])


def drafts(home, scope):
    """Only a locally initialized owner Deck can stage a draft."""
    import json
    from pathlib import Path

    from .auto_attempts import read

    user = Path.home().resolve()
    if (
        home != user / ".local/share/tape-local"
        or not (home / "personal.json").is_file()
    ):
        return []
    root = json.loads((home / "projects.json").read_bytes())[scope]
    result = []
    for c in read(user, root):
        key = digest([scope, c])
        label = Path(c["touched_files"][0]).name
        outcome = {
            "passed_check": "a pytest run passed after the edit",
            "improved": "a benchmark time decreased after the edit",
            "failed_check": "a check failed after the edit",
            "rejected": "the change was rejected",
            "reverted": "the change was reverted",
        }[c["outcome"]]
        summary = f"Edited {label} and {outcome}. Cause unverified."
        subject = re.sub("[^a-zA-Z0-9_]", "_", Path(label).stem)[:48]
        result.append(
            {
                "key": key,
                "private": c,
                "audience": scope,
                "subject": "experiment_" + subject,
                "field": "outcome",
                "summary": summary,
            }
        )
    return result


def approve_draft(
    home, *, scope, key, audience, subject, field, summary, approval=None
):
    draft = next((v for v in drafts(home, scope) if v["key"] == key), None)
    if not draft or not all(
        isinstance(x, str) and x.strip() == x and x
        for x in (audience, subject, field, summary)
    ):
        raise ValueError
    if (
        subject.startswith("statement.")
        or len(summary) > 450
        or any(_PRIVATE.search(x) for x in (subject, field, summary))
    ):
        raise ValueError
    c = draft["private"]
    if c["evidence"]["quote"].casefold() in summary.casefold():
        raise ValueError
    row = {
        "format": _VERSION,
        "audience": audience,
        "subject": subject,
        "field": field,
        "value": summary,
        "observed": c["timestamp"],
    }
    _validate(row, audience)
    question = f"What is the {subject} {field}?".replace("_", " ")
    if not Findings([row], None).evidence(question):
        raise ValueError
    token = digest(["draft-v1", key, row])
    if approval is None:
        return {
            "finding": row,
            "private_sources": [],
            "question": question,
            "approval": token,
        }
    if not secrets.compare_digest(approval, token):
        raise ValueError
    return archive_bytes([row], audience)
