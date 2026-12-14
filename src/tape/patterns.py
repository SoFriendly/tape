"""Store repeated sets of simultaneous field changes once in the video."""

import numpy as np


def pack_changes(matrix):
    """Accept one row per changing field. Fall back on high-entropy input."""
    fields, turns = matrix.shape
    if fields == 0 or fields * turns <= 256:
        return matrix.ravel(), b""
    raw = np.packbits(matrix.T, axis=1)
    # Fixed-width opaque rows avoid an object or string for each turn.
    records = raw.copy(order="C").view(f"V{raw.shape[1]}").ravel()
    codebook, inverse = np.unique(records, return_inverse=True)
    if len(codebook) > 256 or len(codebook) * 2 >= turns:
        return matrix.ravel(), b""
    table = codebook.view(np.uint8).reshape(len(codebook), -1)
    masks = np.unpackbits(table, axis=1, count=fields)
    return masks.ravel(), inverse.astype(np.uint8).tobytes()


def expand_changes(flat, indices, fields, turns):
    if not indices:
        return flat[: fields * turns].reshape(fields, turns)
    if len(indices) != turns:
        raise ValueError("Incorrect pattern index size")
    ids = np.frombuffer(indices, dtype=np.uint8)
    n = int(ids.max()) + 1
    table = flat[: n * fields].reshape(n, fields)
    return table[ids].T
