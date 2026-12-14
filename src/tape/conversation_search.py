"""Explicit search over chronological (session, quote) pairs. Hits are leads only."""

import re
import sqlite3
from contextlib import closing

_STOP = frozenset(
    [
        "a",
        "about",
        "am",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "before",
        "after",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "last",
        "me",
        "most",
        "much",
        "my",
        "of",
        "on",
        "or",
        "our",
        "please",
        "remember",
        "s",
        "should",
        "so",
        "some",
        "tell",
        "than",
        "that",
        "the",
        "their",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    ]
)


def search(rows, query, *, method="turn", limit=5, timestamps=None):
    """Return row positions, breaking ties newest first. No persistent search index."""
    if (
        not isinstance(query, str)
        or len(query) > 1200
        or method not in ("turn", "context", "pair")
        or (timestamps is not None and len(timestamps) != len(rows))
    ):
        raise ValueError("Invalid search")
    words = dict.fromkeys(
        w for w in re.findall(r"[^\W_]+", query.lower()) if w not in _STOP
    )
    if not words:
        return []
    expression = " OR ".join(f'"{w}"' for w in list(words)[:64])
    groups = {}
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE VIRTUAL TABLE docs USING fts5(body, tokenize='porter unicode61')"
        )

        def scores(texts):
            db.execute("DELETE FROM docs")
            db.executemany(
                "INSERT INTO docs(rowid,body) VALUES (?,?)", enumerate(texts)
            )
            return {
                i: -rank
                for i, rank in db.execute(
                    "SELECT rowid,rank FROM docs WHERE docs MATCH ?", (expression,)
                )
            }

        hits = scores(text for _, text in rows)
        if method == "context" and hits:
            for session, text in rows:
                groups.setdefault(session, []).append(text)
            parent = scores(" ".join(texts) for texts in groups.values())
            keys = list(groups)
            weights = {keys[i]: v for i, v in parent.items()}
            scale = max(hits.values()) / max(parent.values(), default=1)
            hits = {
                i: v + 0.5 * scale * weights.get(rows[i][0], 0) for i, v in hits.items()
            }
        ranked = sorted(hits, key=lambda i: (hits[i], i), reverse=True)
        if method == "pair" and ranked:
            # Keep the strongest lead. Surface a later, similarly scored
            # turn beside it. Recency alone cannot establish a correction.
            anchor = ranked[0]
            later = max(
                (
                    i
                    for i in ranked[1:5]
                    if i > anchor
                    and hits[i] >= 0.65 * hits[anchor]
                    and (timestamps is None or timestamps[i] > timestamps[anchor])
                ),
                default=None,
            )
            if later is not None:
                ranked.remove(later)
                ranked.insert(1, later)
        return ranked[:limit]


def with_replies(primary, expanded):
    """Fuse two ranked lists. Give user-only evidence twice the weight."""
    weights = {}
    for order, weight in ((primary, 2), (expanded, 1)):
        for position, key in enumerate(order, 1):
            weights[key] = weights.get(key, 0) + weight / position
    return sorted(weights, key=weights.get, reverse=True)
