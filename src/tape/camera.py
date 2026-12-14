"""Read local camera sidecars and JPEG sequences without executing recorder code."""

import argparse
import itertools
import json
import os
import re
from hashlib import file_digest, sha256
from pathlib import Path

from . import build_receipt, transition
from .bench_evidence import norm
from .memory import Memory

NOTICE = (
    "Serial mentions only. Frame hashes identify file bytes. Neither establishes "
    "which device ran a build, a tested revision or a visual outcome."
)


def _pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate field")
    return obj


def _file(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("Invalid file")


def _mentions(text, aliases):
    words = " " + norm(text.replace("_", " ")) + " "
    labels = {}
    for key in ("device", "controller"):
        matches = sorted(
            label
            for label, alts in aliases.get(key, {}).items()
            if any(" " + norm(a) + " " in words for a in [label, *alts] if norm(a))
        )
        labels[key] = matches
    return labels


def inspect(path, aliases, *, builds=(), profile=None, expected=None):
    """Read only the sibling directory. Never follow a path supplied by a recorder."""
    path = Path(path).absolute()
    if path.resolve() != path or path.suffix != ".json":
        raise ValueError("Invalid sidecar")
    _file(path, 2**20)
    raw = path.read_bytes()
    doc = json.loads(raw, object_pairs_hook=_pairs)
    if doc["ok"] is not True:
        raise ValueError("Incomplete recording")
    frames = doc["frames"]
    count = frames["count"]
    stamps = frames["t_ms"]
    folder = path.with_suffix("")
    if (
        type(count) is not int
        or not 1 <= count <= 4096
        or not isinstance(stamps, list)
        or len(stamps) != count
        or any(type(t) is not int or not 0 <= t < 2**53 for t in stamps)
        or any(a >= b for a, b in itertools.pairwise(stamps))
        or frames["folder"] not in (folder.name, folder.parent.name + "/" + folder.name)
        or folder.is_symlink()
        or not folder.is_dir()
    ):
        raise ValueError("Recording mismatch")
    text = doc["serial"]["text"]
    if not isinstance(text, str):
        raise TypeError("Missing serial text")
    files = sorted(folder.glob("*.jpg"))
    if len(files) != count:
        raise ValueError("Frame count mismatch")
    digest = sha256()
    images = []
    for p in files:
        if not p.name.isprintable():
            raise ValueError("Invalid filename")
        _file(p, 16 * 1024 * 1024)
        with p.open("rb") as stream:
            if stream.read(2) != b"\xff\xd8":
                raise ValueError("Missing JPEG header")
            stream.seek(0)
            checksum = file_digest(stream, "sha256").hexdigest()
        images.append((p, checksum))
        digest.update((p.name + " " + checksum + "\n").encode())
    labels = _mentions(text, aliases)
    timings = re.findall(r"\btotal=(\d{1,8})ms\b", text)
    record = {
        "sidecar_sha256": sha256(raw).hexdigest(),
        "frames_sha256": digest.hexdigest(),
        "frames": count,
        "span_ms": stamps[-1] - stamps[0],
        "serial_mentions": labels,
        "reported_total_ms": int(timings[0]) if len(timings) == 1 else None,
        "tested_revision": None,
        "running_build": build_receipt.match(text, builds),
    }

    if (
        expected is not None
        and (record["sidecar_sha256"], record["frames_sha256"], count) != expected
    ):
        raise ValueError("Capture changed")
    if transition.selected(profile, path):
        result = transition.measure(images, profile)
        if result["status"] == "measured":
            for key in ("edge_overshoot", "held_black_overshoot"):
                peak = result[key]
                peak["t_ms"] = stamps[peak["frame_index"]]
        record["transition"] = result
    return record


def discover(directory, aliases, *, builds=(), profile=None):
    root = Path(directory).absolute()
    if root.resolve() != root or not root.is_dir():
        raise ValueError("Invalid capture directory")
    captures = []
    skipped = 0
    for path in sorted(root.glob("*.json")):
        try:
            captures.append(inspect(path, aliases, builds=builds, profile=profile))
        except (ValueError, KeyError, TypeError, OSError, RecursionError, RuntimeError):
            skipped += 1
    return captures, skipped


def _boot(home, ref, source, aliases, tree_cache):
    """A reviewed standalone boot log can identify a candidate tree, never a test."""
    import subprocess

    from . import catalog, inclusion

    root = Path(json.loads((home / "bench-media.json").read_bytes())["root"])
    if Path(ref["file"]).is_absolute() or "sha256" not in ref:
        return None
    path = root / ref["file"]
    if (
        not root.is_absolute()
        or not path.is_relative_to(root)
        or path.resolve() != path
        or path.suffix != ".json"
    ):
        return None
    _file(path, 2**20)
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != ref["sha256"]:
        return {"status": "unverified"}
    doc = json.loads(raw, object_pairs_hook=_pairs)
    if doc["ok"] is not True or "frames" in doc:
        return None
    text = doc["serial"]["text"]
    starts = [
        line
        for line in text.splitlines()
        if "Starting " in line and " version " in line
    ]
    if not starts:
        return None
    result = {
        "status": "matched",
        "serial_source": source,
        "serial_mentions": _mentions(text, aliases),
        "tested_revision": None,
        "limits": "Standalone boot log only. A version suffix may match a local Git tree. It cannot establish checkout changes, the running binary, or which recording used it.",
    }
    # A startup trace may enumerate every driver probed. Multiple labels
    # cannot identify the hardware that was actually active.
    for field, labels in result["serial_mentions"].items():
        if len(labels) > 1:
            result.setdefault("ambiguous_mentions", {})[field] = len(labels)
            result["serial_mentions"][field] = []
    if len(starts) != 1:
        return result
    match = re.fullmatch(
        r"(?:\[\w+\] )*Starting ([A-Za-z0-9_.-]{1,48}) version "
        r"[0-9][A-Za-z0-9._+-]{0,100}-([a-f0-9]{7,64})",
        starts[0],
    )
    if not match:
        return result
    product, prefix = match.groups()
    result["reported_prefix"] = prefix
    try:
        sdk = json.loads((home / "sdk.json").read_bytes())
        scope = sdk["consumer_scope"]
        if not re.match(
            re.escape(product.casefold()) + r"(?:[-_.]|$)", scope.casefold()
        ):
            return result
        cache = tree_cache if tree_cache is not None else {}
        key = (scope, sdk["path"], prefix)
        if key not in cache:
            cache[key] = None
            cache[key] = inclusion.gitlink(
                catalog.projects(home)[scope], sdk["path"], prefix=prefix
            )
        if not cache[key]:
            return result
        head, pin = cache[key]
        result["candidate_tree"] = {
            "consumer": scope,
            "commit": head,
            "dependency": sdk["path"],
            "pin": pin,
        }
    except (
        OSError,
        TypeError,
        KeyError,
        AttributeError,
        ValueError,
        subprocess.SubprocessError,
    ):
        pass
    return result


def verified(home, data, source, *, tree_cache=None):
    """Require both pins for frames. A standalone boot log has its own pin."""
    cfg = home / "bench-media.json"
    if not cfg.is_file() or cfg.is_symlink():
        return None
    ref = data["sources"].get(source, {})
    name = ref.get("directory") or ref.get("file")
    if not isinstance(name, str):
        return None
    directory = name if "directory" in ref else name.removesuffix(".json")
    if (
        "." == directory
        or ".." in Path(directory).parts
        or Path(directory).is_absolute()
    ):
        return None
    matched = []
    for field, value in (("file", directory + ".json"), ("directory", directory)):
        found = [(k, v) for k, v in data["sources"].items() if v.get(field) == value]
        if (
            field == "directory"
            and not found
            and name.endswith(".json")
            and "file" in ref
        ):
            try:
                return _boot(home, ref, source, data.get("aliases", {}), tree_cache)
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                RecursionError,
                RuntimeError,
            ):
                return None
        if len(found) != 1:
            return None
        matched.append(found[0])
    (log_id, log), (film_id, film) = matched
    if source not in (log_id, film_id):
        return None
    try:
        root = Path(json.loads(cfg.read_bytes())["root"])
        if not root.is_absolute() or root.resolve() != root:
            return None
        builds = [r["build"] for r in data["sources"].values() if "build" in r]
        path = root / log["file"]
        record = inspect(
            path,
            data["aliases"],
            builds=builds,
            profile=transition.profile(home, path.parent),
            expected=(log["sha256"], film["sha256"], film["frames"]),
        )
    except (OSError, ValueError, KeyError, TypeError, RecursionError, RuntimeError):
        return {"status": "unverified"}
    return {
        "status": "matched",
        "serial_source": log_id,
        "frame_source": film_id,
        "limits": NOTICE,
        **record,
    }


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--aliases", type=Path)
    parser.add_argument("--build", type=Path, action="append", default=[])
    parser.add_argument("--transition", type=Path)
    args = parser.parse_args(argv)
    aliases = json.loads(args.aliases.read_bytes()) if args.aliases else {}
    captures, skipped = discover(
        args.directory,
        aliases,
        builds=[build_receipt.read(p) for p in args.build],
        profile=json.loads(args.transition.read_bytes()) if args.transition else None,
    )
    if not captures:
        parser.error("No complete camera captures")
    os.umask(0o077)
    if args.output.exists() or args.output.is_symlink():
        parser.error("Choose a new output file")
    with Memory(args.output) as tape:
        for record in captures:
            tape.record("camera", record)
    print(json.dumps({"captures": len(captures), "skipped": skipped, "limits": NOTICE}))


if __name__ == "__main__":
    main()
