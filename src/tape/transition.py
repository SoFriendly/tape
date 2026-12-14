"""Opt-in fixed-camera luminance measurements on one aligned transition."""

import json
from fnmatch import fnmatchcase
from hashlib import sha256
from io import BytesIO

import numpy as np
from PIL import Image

METHOD = "normalized-transition-v1"


def profile(home, directory):
    path = home / "camera-transition.json"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        raw = json.loads(path.read_bytes())
        if raw["directory"] == str(directory):
            return raw["profile"]
    except (ValueError, KeyError, TypeError, OSError, RecursionError):
        return None
    return None


def selected(config, path):
    return (
        isinstance(config, dict)
        and isinstance(config.get("pattern"), str)
        and fnmatchcase(path.name, config["pattern"])
    )


def _decode(path, checksum, size, crop):
    if (
        path.is_symlink()
        or path.resolve() != path
        or path.stat().st_size > 16 * 1024 * 1024
    ):
        raise ValueError
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != checksum:
        raise ValueError
    with Image.open(BytesIO(raw), formats=["JPEG"]) as image:
        if image.size != size:
            raise ValueError
        return np.asarray(image.crop(crop).convert("L"), dtype=np.float32)


def _measure(images, config):
    width, height = config["size"]
    left, top, right, bottom = config["crop"]
    start, end = config["window"]
    before, after, n = config["before"], config["after"], config["count"]
    if (
        not all(
            type(i) is int
            for i in (
                width,
                height,
                left,
                top,
                right,
                bottom,
                start,
                end,
                before,
                after,
                n,
            )
        )
        or not (0 <= left < right <= width and 0 <= top < bottom <= height)
        or width * height > 16_000_000
        or n != len(images)
        or not (0 < before <= start < end <= n - after < n)
        or (right - left) * (bottom - top) * (before + after + end - start) > 16_000_000
    ):
        raise ValueError

    def stack(indices):
        return np.stack(
            [_decode(*images[i], (width, height), config["crop"]) for i in indices]
        )

    first = stack(range(before))
    last = stack(range(n - after, n))
    background = (first.mean(0) > 130) & (last.mean(0) > 130)
    if not background.any():
        raise ValueError

    def normalize(a):
        median = np.median(a[:, background], axis=1)
        if np.any(median <= 0):
            raise ValueError
        a /= median[:, None, None]
        return a

    old = normalize(first).mean(0)
    ref = normalize(last).mean(0)
    mid = normalize(stack(range(start, end)))
    edge = (old > 0.94) & (ref > 0.68) & (ref < 0.83)
    held = (old < 0.60) & (ref < 0.60)
    if not edge.any() or not held.any():
        raise ValueError
    incoming = (ref[edge] - mid[:, edge]).mean(1)
    dark = np.maximum(0, np.minimum(old[held], ref[held]) - mid[:, held]).mean(1)

    def peak(series, mask):
        idx = int(series.argmax())
        return {
            "value": round(float(series[idx]) * 100, 2),
            "frame_index": start + idx,
            "pixels": int(mask.sum()),
        }

    return {
        "status": "measured",
        "method": METHOD,
        "edge_overshoot": peak(incoming, edge),
        "held_black_overshoot": peak(dark, held),
        "size": [width, height],
        "crop": config["crop"],
        "window": [start, end],
        "before": before,
        "after": after,
        "limits": "Normalized brightness points. Zero-based frame indices. Compare only aligned captures with matching conditions. No perceptual verdict.",
    }


def measure(images, config):
    try:
        return _measure(images, config)
    except (
        Image.DecompressionBombError,
        OSError,
        TypeError,
        KeyError,
        ValueError,
        RuntimeError,
        OverflowError,
    ):
        return {"status": "unavailable", "method": METHOD}
