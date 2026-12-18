"""Tiny local ONNX embedding + linear decision heads for save/recall classification.

Uses the same local fastembed MiniLM model as tape.related, with pure-NumPy
logistic regression weights (~25 KB) stored in models/decisions.npz.
No PyTorch, no generative LLM, no network calls at inference time.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from threading import Lock

import numpy as np

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
CACHE_DIR = Path.home() / ".cache" / "fastembed"
WEIGHTS_PATH = Path(__file__).resolve().parent / "models" / "decisions.npz"

_LOCK = Lock()
_EMBEDDER = None
_EMBEDDER_CHECKED = False
_HEADS: dict[str, tuple[np.ndarray, np.ndarray, tuple[str, ...], float]] | None = None


def _load_embedder():
    global _EMBEDDER, _EMBEDDER_CHECKED
    if _EMBEDDER_CHECKED:
        return _EMBEDDER
    with _LOCK:
        if _EMBEDDER_CHECKED:
            return _EMBEDDER
        _EMBEDDER_CHECKED = True
        try:
            from fastembed import TextEmbedding
        except ImportError:
            return None
        for kwargs in (
            {"cache_dir": str(CACHE_DIR), "local_files_only": True, "threads": 2},
            {"local_files_only": True, "threads": 2},
        ):
            try:
                _EMBEDDER = TextEmbedding(MODEL, **kwargs)
                return _EMBEDDER
            except Exception:
                continue
        return None


def _load_heads():
    global _HEADS
    if _HEADS is not None:
        return _HEADS
    with _LOCK:
        if _HEADS is not None:
            return _HEADS
        if not WEIGHTS_PATH.is_file():
            _HEADS = {}
            return _HEADS
        loaded = {}
        with np.load(WEIGHTS_PATH, allow_pickle=False) as data:
            names = [str(n) for n in data["heads"]]
            for name in names:
                W = data[f"{name}_W"].astype(np.float32, copy=False)
                b = data[f"{name}_b"].astype(np.float32, copy=False)
                labels = tuple(str(x) for x in data[f"{name}_labels"])
                threshold = float(data[f"{name}_threshold"].item())
                loaded[name] = (W, b, labels, threshold)
        _HEADS = loaded
        return _HEADS


def available() -> bool:
    """Return True if the local ONNX embedder and decision weights are both ready."""
    return _load_embedder() is not None and bool(_load_heads())


def ensure_model() -> bool:
    """Download the small local MiniLM ONNX model into CACHE_DIR if not cached."""
    global _EMBEDDER, _EMBEDDER_CHECKED
    if available():
        return True
    try:
        from fastembed import TextEmbedding

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        model = TextEmbedding(MODEL, cache_dir=str(CACHE_DIR), threads=2)
    except Exception:
        return False
    with _LOCK:
        _EMBEDDER = model
        _EMBEDDER_CHECKED = True
    return bool(_load_heads())


def embed(texts: list[str]) -> np.ndarray | None:
    """Return L2-normalized (N, 384) float32 embeddings, or None if unavailable."""
    model = _load_embedder()
    if model is None:
        return None
    if not texts:
        return np.empty((0, 384), dtype=np.float32)
    matrix = np.asarray(list(model.embed(texts)), dtype=np.float32)
    if matrix.ndim != 2 or len(matrix) != len(texts) or not np.isfinite(matrix).all():
        raise ValueError("Invalid embedding matrix")
    norms = np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
    return matrix / norms


@lru_cache(maxsize=512)
def _embed_one(text: str) -> bytes | None:
    mat = embed([text])
    return None if mat is None else mat[0].tobytes()


def _vector(text: str) -> np.ndarray | None:
    raw = _embed_one(text)
    return None if raw is None else np.frombuffer(raw, dtype=np.float32)


def _softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - np.max(logits, axis=-1, keepdims=True)
    exps = np.exp(shifted)
    return exps / np.sum(exps, axis=-1, keepdims=True)


def predict_batch(head: str, texts: list[str]) -> list[tuple[str, float]] | None:
    """Classify a batch of texts using a named linear head. Returns None if unavailable."""
    if not texts:
        return []
    heads = _load_heads()
    if head not in heads:
        return None
    vecs = embed(texts)
    if vecs is None:
        return None
    W, b, labels, threshold = heads[head]
    probs = _softmax(vecs @ W.T + b)
    out = []
    for row in probs:
        idx = int(np.argmax(row))
        label = labels[idx]
        conf = float(row[idx])
        if label != "none" and conf < threshold:
            out.append(("none", float(row[0])))
        else:
            out.append((label, conf))
    return out


def predict(head: str, text: str) -> tuple[str, float] | None:
    """Classify a single text using a named linear head. Returns None if unavailable."""
    heads = _load_heads()
    if head not in heads:
        return None
    vec = _vector(text)
    if vec is None:
        return None
    W, b, labels, threshold = heads[head]
    probs = _softmax((vec @ W.T + b)[None, :])[0]
    idx = int(np.argmax(probs))
    label = labels[idx]
    conf = float(probs[idx])
    if label != "none" and conf < threshold:
        return ("none", float(probs[0]))
    return (label, conf)


def similarity(query: str, candidates: list[str]) -> np.ndarray | None:
    """Return cosine similarities between query and each candidate, or None if unavailable."""
    if not candidates:
        return np.empty((0,), dtype=np.float32)
    q = _vector(query)
    if q is None:
        return None
    mat = embed(candidates)
    if mat is None:
        return None
    return mat @ q
