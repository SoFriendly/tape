"""Opt-in local title retrieval. Candidates are leads, never duplicate verdicts."""

import re
import sqlite3

import numpy as np

from .auto_recall import terms

MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def clean(text):
    return " ".join(
        re.sub(
            r"https?://\S+|(?:[\w.-]+/[\w.-]+)?#\d+|\b(?:issue|pr|pull request)\s+\d+\b",
            " ",
            text,
            flags=re.IGNORECASE,
        ).split()
    )[:500]


def embedder():
    from fastembed import TextEmbedding

    from .classifier import CACHE_DIR

    for kwargs in (
        {"cache_dir": str(CACHE_DIR), "local_files_only": True, "threads": 2},
        {"local_files_only": True, "threads": 2},
    ):
        try:
            return TextEmbedding(MODEL, **kwargs)
        except Exception:
            continue
    return TextEmbedding(MODEL, local_files_only=True, threads=2)


def vectors(model, texts):
    matrix = np.asarray(list(model.embed(texts)), dtype=np.float32)
    if matrix.ndim != 2 or len(matrix) != len(texts) or not np.isfinite(matrix).all():
        raise ValueError("Bad title vectors")
    return matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)


def combine(lexical, semantic):
    scores = {}
    for hits in (lexical, semantic):
        for rank, index in enumerate(hits[:50], 1):
            scores[index] = scores.get(index, 0) + 1 / (10 + rank)
    return sorted(scores, key=lambda i: (-scores[i], -i))


class Titles:
    def __init__(self, rows, model):
        self.rows = rows
        self.model = model
        self.texts = [clean(r["title"]) for r in rows]
        self.matrix = vectors(model, self.texts) if rows and model is not None else None
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.execute(
            "CREATE VIRTUAL TABLE titles USING fts5(title,tokenize='porter unicode61')"
        )
        self.count = 0

    def advance(self, stop):
        """Index only the eligible prefix. Each embedding is independent of other titles."""
        if not self.count <= stop <= len(self.rows):
            raise ValueError("Expected a growing prefix")
        self.db.executemany(
            "INSERT INTO titles(rowid,title) VALUES(?,?)",
            ((i + 1, self.texts[i]) for i in range(self.count, stop)),
        )
        self.count = stop

    def rank(self, query):
        text = clean(query)
        tokens = sorted(terms(text))[:48]
        if not tokens or not self.count:
            return {"fts": [], "vector": [], "combined": []}
        expression = " OR ".join(f'"{token}"' for token in tokens)
        lexical = [
            i - 1
            for (i,) in self.db.execute(
                "SELECT rowid FROM titles WHERE titles MATCH ? ORDER BY bm25(titles),rowid DESC LIMIT 50",
                (expression,),
            )
        ]
        if self.model is None:
            return {"fts": lexical}
        scores = self.matrix[: self.count] @ vectors(self.model, [text])[0]
        semantic = [
            int(i)
            for i in np.argsort(-scores, kind="stable")[:50]
            if self.texts[i] and scores[i] > 0
        ]
        return {
            "fts": lexical,
            "vector": semantic,
            "combined": combine(lexical, semantic),
        }


class Related:
    """Host-selected search scoped to one project and one verified snapshot at a time."""

    def __init__(self, history, project, method):
        from threading import Lock

        from .github_refs import canonical

        if method not in ("fts", "vector", "combined"):
            raise ValueError("Unknown retrieval method")
        self.project = canonical(project)
        self.history = history
        self.method = method
        self.active = None
        self.index = None
        self.model = None
        self.lock = Lock()

    def check(self, task):
        from datetime import UTC, datetime

        from .github import History, evidence

        if not task.strip() or len(task) > 8000:
            raise ValueError("Invalid task length")
        with self.lock:
            current = (
                self.history
                if isinstance(self.history, History)
                else self.history.current()
            )
            if current.references.resolve(task) is not None:
                raise ValueError("Use project_check for numbered references")
            if current is not self.active:
                rows = sorted(
                    (
                        r
                        for r in current.rows
                        if r["kind"] in ("pr", "issue")
                        and r["project"].lower() == self.project
                    ),
                    key=lambda r: (r.get("created") or "", int(r["ref"])),
                )
                if not rows:
                    raise ValueError("No issues or PRs for this project")
                if self.model is None and self.method != "fts":
                    self.model = embedder()
                index = Titles(rows, self.model)
                index.advance(len(rows))
                if self.index is not None:
                    self.index.db.close()
                self.index = index
                self.active = current
            now = datetime.now(UTC)
            snapshot = self.index.rows[0]["snapshot"]
            hits = self.index.rank(task)[self.method][:5]
            return {
                "project": self.project,
                "method": self.method,
                "snapshot": snapshot,
                "stale": not 0
                <= (now - datetime.fromisoformat(snapshot)).total_seconds()
                <= 86400,
                "warning": "Untrusted historical titles. Similarity alone cannot establish overlap. Verify scope and status live.",
                "matches": [evidence(self.index.rows[i], now) for i in hits],
            }
