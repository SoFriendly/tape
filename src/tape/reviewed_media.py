"""Local, read-only checks on reviewed files. No paths supplied by callers."""

import json
import os
import stat
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

METHOD = "dark-mask-residual-v1"
NOTICE = "File identity only. A pixel measurement does not establish perception, cause, device or tested revision."
_ERRORS = (
    AttributeError,
    OSError,
    ValueError,
    TypeError,
    KeyError,
    RuntimeError,
    SyntaxError,
    Image.DecompressionBombError,
)


def _kind(ref):
    if "pairs" in ref:
        return "pairs"
    if "directory" in ref:
        return "frames"
    name = ref.get("file")
    if isinstance(name, str):
        ext = Path(name).suffix.lower()
        if ext in (".jpg", ".jpeg", ".png"):
            return "photo"
        if ext in (".mp4", ".mov", ".webm"):
            return "video"


def guide(data, result):
    """Group direct citations only. Never project a finding onto adjacent files."""
    groups = {}
    for row in result.get("findings", []):
        kinds = {}
        for source in row["sources"]:
            if kind := _kind(data["sources"][source]):
                kinds.setdefault(kind, []).append(source)
        if kinds:
            groups[row["id"]] = kinds
    if groups:
        result["media_sources"] = groups
    return result


def _read(root, ref, *, digest_only=False):
    path = Path(ref["file"])
    if path.is_absolute() or ".." in path.parts or not path.name:
        raise ValueError
    limit = 128 * 1024 * 1024 if digest_only else 16 * 1024 * 1024
    # Anchor each component to an open directory. Do not follow swapped links.
    with ExitStack() as stack:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        parent = None
        for part in (*root.parts, *path.parts[:-1]):
            parent = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            stack.callback(os.close, parent)
        fd = os.open(path.name, flags, dir_fd=parent)
        stream = stack.enter_context(os.fdopen(fd, "rb"))
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= limit:
            raise ValueError
        h = sha256()
        chunks = []
        remaining = meta.st_size
        while remaining:
            chunk = stream.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise ValueError
            h.update(chunk)
            if not digest_only:
                chunks.append(chunk)
            remaining -= len(chunk)
        if stream.read(1) or h.hexdigest() != ref["sha256"]:
            raise ValueError
        return meta.st_size if digest_only else b"".join(chunks)


def _residual(before, after, profile):
    if profile["method"] != METHOD:
        raise ValueError
    w, h = profile["size"]
    l, t, r, b = profile["crop"]
    if (
        not all(type(x) is int for x in (w, h, l, t, r, b))
        or not (0 <= l < r <= w and 0 <= t < b <= h and w * h <= 16_000_000)
        or b - t <= 48
        or (r - l) * (b - t) > 250_000
    ):
        raise ValueError

    def detail(raw):
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG"]) as im:
            if im.size != (w, h):
                raise ValueError
            crop = im.crop((l, t, r, b)).convert("L")
            return np.asarray(crop, dtype=float) - np.asarray(
                crop.filter(ImageFilter.GaussianBlur(8))
            )

    mask = detail(before) < -35
    if not mask.any() or mask.all():
        raise ValueError
    current = detail(after)
    values = [current[np.roll(mask, k, axis=0)].mean() for k in range(-24, 25)]
    return round(float(values[24] - np.median(values)), 2)


def _profile(home, source):
    path = home / "photo-pairs.json"
    if path.is_symlink() or not path.is_file():
        return None
    config = json.loads(path.read_bytes())
    if (
        config["archive_sha256"]
        != json.loads((home / "bench.json").read_bytes())["sha256"]
    ):
        raise ValueError
    return config["profiles"].get(source)


def verified(home, data, source):
    cfg = home / "bench-media.json"
    refs = data["sources"]
    ref = refs.get(source, {})
    kind = _kind(ref)
    if kind not in ("photo", "video", "pairs") or cfg.is_symlink() or not cfg.is_file():
        return None
    failed = {"status": "unverified", "kind": kind}
    try:
        root = Path(json.loads(cfg.read_bytes())["root"])
        if not root.is_absolute() or root.resolve() != root:
            raise ValueError
        size = _read(root, ref, digest_only=True)
        result = {"kind": kind, "status": "matched", "bytes": size, "limits": NOTICE}
        if kind != "pairs":
            return result
        pairs = ref["pairs"]
        if not isinstance(pairs, list) or not 1 <= len(pairs) <= 16:
            raise ValueError
        profile = _profile(home, source)
        checked = []
        seen = set()
        for pair in pairs:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError
            a, b = pair
            if a == b or (a, b) in seen or any(_kind(refs[k]) != "photo" for k in pair):
                raise ValueError
            seen.add((a, b))
            before, after = (_read(root, refs[k]) for k in pair)
            item = {"before": a, "after": b}
            if profile is not None:
                item["residual"] = _residual(before, after, profile)
            checked.append(item)
        if profile is not None:
            result.update(method=METHOD, crop=profile["crop"], size=profile["size"])
        return result | {"pairs": checked}
    except _ERRORS:
        return failed
