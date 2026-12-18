"""Local decision-head cues for review. No device, cause or validation inference."""

import re

from . import classifier

KINDS = ("correction", "unchanged", "improvement", "regression", "praise", "problem")
_QUESTION_START = re.compile(
    r"^\s*(?:is|are|was|were|has|have|did|does|do|would|could|should|can|will)\b",
    re.IGNORECASE,
)


def evidence(quote):
    """At most one verbatim clause per outcome kind. Abstains on questions and quotes."""
    if not quote or not classifier.available():
        return {}
    clauses = []
    for sentence in re.finditer(r"[^.!?\n]+[.!?]?", quote):
        text = sentence[0].strip()
        if (
            not text
            or _QUESTION_START.match(text)
            or text.endswith("?")
            or any(c in text for c in ('"', "“", "”", "`"))
            or text.startswith(">")
        ):
            continue
        for part in re.split(
            r"\b(?:but|however|although|yet)\b|[;]", text, flags=re.IGNORECASE
        ):
            clause = part.strip(" ,;.")
            if clause:
                clauses.append(clause)
    if not clauses:
        return {}
    preds = classifier.predict_batch("outcome", clauses)
    if not preds:
        return {}
    found = {}
    for clause, (label, _conf) in zip(clauses, preds, strict=True):
        if label != "none":
            found.setdefault(label, clause)
    return found
