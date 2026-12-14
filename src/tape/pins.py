"""Owner-approved, verbatim session quotes for private agent recall."""

import re
from pathlib import Path

from .auto_recall import words
from .peer import digest
from .personal import Personal
from .review_quotes import candidate
from .session_reports import capture, collect
from .statements import record, selector

_QUESTIONS = {
    "preference": "What do I prefer for {}?",
    "decision": "What did we decide for {}?",
    "trial": "What did we try for {}?",
}


def _original(view, key):
    if not view.review:
        raise ValueError
    for i, row in enumerate(view.rows()):
        if (
            not row["subject"].startswith("review.")
            or digest([view.scope, i, row]) != key
        ):
            continue
        # Never trust a quote or citation supplied by the caller. Validate the
        # original line again even if size and modification time are unchanged.
        for (agent, path), (_, rows) in view.cache.items():
            if row not in rows:
                continue
            root = view.logs[agent]
            if root.is_symlink() or path.resolve() != root.resolve() / path.relative_to(
                root
            ):
                raise ValueError
            if row in collect([path], agent, view.project, user_extractor=candidate):
                return row
        break
    raise ValueError


def pin(view, root, key, kind, topic, clear=False, approval=None):
    """Without approval return a preview. Never publish or alter the source."""
    if (
        kind not in _QUESTIONS
        or type(clear) is not bool
        or not re.fullmatch(r"[a-zA-Z0-9-]+(?: [a-zA-Z0-9-]+){0,4}", topic)
    ):
        raise ValueError
    original = _original(view, key)
    quote = original["state"]["user quote"]
    result = record(kind, topic, quote)
    if not result:
        raise ValueError
    subject, state = result
    person = Personal(root, view.scope)
    question = _QUESTIONS[kind].format(topic)
    row = {"subject": subject, "state": state, "source": original["source"]}
    # Verify this question can actually select the intended field before saving.
    if selector(subject, words(question)) != kind or not person._field(
        row, subject, words(question), 0
    ):
        raise ValueError
    if clear:
        row["state"] = {}
    card = {"scope": view.scope, "question": question, "row": row, "clear": clear}
    expected = digest([key, str(Path(root).resolve()), card])
    if approval is None:
        return {**card, "approval": expected}
    if approval != expected:
        raise ValueError
    added = capture(person, [row])
    hit = person.evidence(question)
    return {
        "added": added,
        "current": bool(
            hit and hit["source"] == row["source"] and hit["subject"] == subject
        ),
    }
