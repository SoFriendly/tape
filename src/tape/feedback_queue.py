"""Rank local review leads using message features alone, before archive enrichment."""

import re

from .outcome_cues import evidence

_OBSERVED = re.compile(
    r"\b(?:i|we) (?:can |could |still |just |already )?(?:see|saw|noticed?|heard|observed|tried|tested|checked|verified|confirmed|retested|reproduced)\b",
    re.IGNORECASE,
)


def signals(entry):
    if entry["speaker"] != "user":
        return ()
    quote = entry["quote"]
    label = entry["label"]
    cues = evidence(quote)
    reasons = []
    if label == "feedback" or cues:
        reasons.append("feedback wording")
    if label in {"failure", "experiment", "trial", "correction"}:
        reasons.append(label + " wording")
    if reasons and _OBSERVED.search(quote):
        reasons.append("first-person observation")
    if len(cues) > 1:
        reasons.append("multiple outcome cues")
    if entry.get("image_context"):
        reasons.append("recent tool images")
    if entry.get("images"):
        reasons.append("attached image")
    return tuple(reasons)


def priority(reasons):
    visual = "recent tool images" in reasons or "attached image" in reasons
    wording = any(r.endswith(" wording") for r in reasons)
    return (visual and wording, wording, len(reasons))


def context_before(user_turns):
    """Earlier visible user messages only, within one uninterrupted local segment."""
    prior = []
    previous = None
    context = {}
    for segment, entry in user_turns:
        if not entry or segment is None:
            prior.clear()
            continue
        source = entry["source"]
        identity = (segment, source["agent"], source["session"])
        stamp = source["timestamp"]
        if identity != previous or (prior and stamp < prior[-1]["source"]["timestamp"]):
            prior.clear()
        previous = identity
        prior = [row for row in prior[-3:] if stamp - row["source"]["timestamp"] <= 900]
        if prior:
            context[source["turn"]] = prior.copy()
        prior.append({"source": source, "quote": entry["quote"]})
    return context


def contextual_text(entry):
    return " ".join(
        [entry["quote"], *(r["quote"] for r in entry.get("prior_user", []))]
    )
