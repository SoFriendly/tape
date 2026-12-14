"""Literal user wording for local review. No device, cause or validation inference."""

import re

_PATTERNS = {
    "correction": r"correction|i was (?:wrong|mistaken)|scratch that|false alarm|take that back|i stand corrected|(?:not|isn['’]?t|wasn['’]?t) (?:actually )?(?:a )?(?:regression|problem|issue|bug)",
    "unchanged": r"unchanged|no (?:visible |noticeable )?(?:difference|improvement|change)|(?:just )?the same as before|no better",
    "improvement": r"better|improved|improvement|smoother|faster|fixed|resolved",
    "regression": r"worse|worsened|regressed|regression|slower",
    "praise": r"(?:look|sound|feel|seem|work)(?:s|ed|ing)? (?:really |pretty |so )?(?:good|great|fine|perfect|well)|worked",
    "problem": r"nasty|terrible|awful|unacceptable|weird|broken|crashed|failed|still happens|still broken|same problem|doesn['’]?t work|didn['’]?t work",
}
KINDS = tuple(_PATTERNS)
_RULES = [
    (kind, re.compile(r"\b(?:" + pattern + r")\b", re.IGNORECASE))
    for kind, pattern in _PATTERNS.items()
]
_UNCERTAIN = re.compile(
    r"\b(?:if|perhaps|maybe|might|would|should|could|can|will|wish|want|hope|expect|expected|need|avoid|prevent|try|please|whether|assuming|suggest|think|suppose|make|ensure|verify|check|test for|how|why|what|which)\b",
    re.IGNORECASE,
)
_NEGATIVE = re.compile(
    r"\b(?:not|no|never|without|hardly|barely|neither|less|\w+n['’]?t)\b", re.IGNORECASE
)


def evidence(quote):
    """At most one verbatim cue per kind. Reject questions and ambiguous negation."""
    found = {}
    for sentence in re.finditer(r"[^.!?\n]+[.!?]?", quote):
        text = sentence[0]
        if (
            re.match(
                r"^\s*(?:is|are|was|were|has|have|did|does|do)\b", text, re.IGNORECASE
            )
            or text.endswith("?")
            or any(c in text for c in ('"', "“", "”", "`"))
            or text.lstrip().startswith(">")
        ):
            continue
        for clause in re.split(
            r"\b(?:but|however|although|yet)\b|[;]", text, flags=re.IGNORECASE
        ):
            if _UNCERTAIN.search(clause):
                continue
            blocked = []
            for kind, rule in _RULES:
                for m in rule.finditer(clause):
                    if any(lo <= m.start() < hi for lo, hi in blocked):
                        continue
                    if _NEGATIVE.search(clause[: m.start()]):
                        continue
                    if kind not in ("correction", "unchanged") and _NEGATIVE.search(
                        clause[m.end() :]
                    ):
                        continue
                    blocked.append(m.span())
                    found.setdefault(kind, m[0])
    return found
