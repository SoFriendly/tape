"""Capture a local build without retaining commands, paths, environment or stdout."""

import argparse
import json
import os
import re
import subprocess
import time
from hashlib import file_digest, sha256
from pathlib import Path

from .ci import SHA, git
from .inclusion import commit
from .trials import fingerprint

FORMAT = "tape-build-v1"
_FIELDS = {
    "format",
    "head",
    "dirty",
    "inputs_sha256",
    "binary_sha256",
    "started_ns",
    "finished_ns",
}


def validate(record):
    if (
        not isinstance(record, dict)
        or set(record) != _FIELDS
        or record["format"] != FORMAT
        or not commit(record["head"])
        or type(record["dirty"]) is not bool
        or not all(
            isinstance(record[k], str) and SHA.fullmatch(record[k])
            for k in ("inputs_sha256", "binary_sha256")
        )
        or not all(type(record[k]) is int for k in ("started_ns", "finished_ns"))
        or not 0 < record["started_ns"] <= record["finished_ns"] < 2**63
    ):
        raise ValueError("Invalid build receipt")
    return record


def encode(record):
    return (
        json.dumps(validate(record), sort_keys=True, separators=(",", ":")).encode()
        + b"\n"
    )


def read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2048:
        raise ValueError("Expected a local build receipt")
    raw = path.read_bytes()
    record = json.loads(raw)
    if raw != encode(record):
        raise ValueError("Noncanonical build receipt")
    return record


def source(record):
    return {"build": record, "sha256": sha256(encode(record)).hexdigest()}


def snapshot(root, inputs):
    if Path(git(root, "rev-parse", "--show-toplevel")) != root:
        raise ValueError("Expected repository root")
    head = git(root, "rev-parse", "--verify", "HEAD")
    dirty = bool(
        git(
            root,
            "-c",
            "core.fsmonitor=false",
            "status",
            "--porcelain=v1",
            "--untracked-files=normal",
            "--ignore-submodules=none",
        )
    )
    return head, dirty, fingerprint(root, inputs)


def build(root, inputs, binary, command):
    """Observe both boundaries. The caller chooses and trusts the build command."""
    root = Path(root).resolve(strict=True)
    binary = Path(binary)
    if not binary.is_absolute():
        binary = root / binary
    if binary.exists() or binary.is_symlink() or binary.resolve() != binary:
        raise ValueError("Choose a new binary path without symlinks")
    inputs = tuple(inputs)
    before = snapshot(root, inputs)
    started = time.time_ns()
    subprocess.run(command, cwd=root, check=True)
    if binary.resolve() != binary or not binary.is_file() or not binary.stat().st_size:
        raise ValueError("Expected a new nonempty binary")
    with binary.open("rb") as f:
        checksum = file_digest(f, "sha256").hexdigest()
    after = snapshot(root, inputs)
    if before[0] != after[0] or before[2] != after[2]:
        raise ValueError("Revision or declared inputs changed during build")
    return validate(
        {
            "format": FORMAT,
            "head": before[0],
            "dirty": before[1] or after[1],
            "inputs_sha256": before[2],
            "binary_sha256": checksum,
            "started_ns": started,
            "finished_ns": time.time_ns(),
        }
    )


def match(text, receipts):
    """An explicitly reported running binary is distinct from an intended flash target."""
    lines = [s for s in text.splitlines() if "TAPE_RUNNING_SHA256" in s]
    if not lines:
        return {"status": "absent"}
    m = re.fullmatch(r"TAPE_RUNNING_SHA256=([0-9a-f]{64})", lines[0])
    if len(lines) != 1 or not m:
        return {"status": "ambiguous"}
    hits = {
        source(r)["sha256"]: r for r in receipts if validate(r)["binary_sha256"] == m[1]
    }
    if len(hits) != 1:
        return {"status": "ambiguous" if hits else "unmatched"}
    digest, record = next(iter(hits.items()))
    return {
        "status": "reported_match",
        "receipt_sha256": digest,
        "head": record["head"],
        "dirty": record["dirty"],
        "binary_sha256": record["binary_sha256"],
        "limits": "Reported artifact digest only. Checkout HEAD is a base revision. No independent device verification.",
    }


def main(argv=None, *, prog=None):
    p = argparse.ArgumentParser(prog=prog, description=__doc__)
    p.add_argument("--repo", type=Path, default=Path.cwd())
    p.add_argument("--input", action="append", required=True)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--receipt", type=Path, required=True)
    p.add_argument("command", nargs=argparse.REMAINDER)
    args = p.parse_args(argv)
    if args.command[:1] != ["--"] or len(args.command) < 2:
        p.error("Supply -- followed by the build command")
    if args.receipt.exists() or args.receipt.is_symlink():
        p.error("Choose a new receipt file")
    record = build(args.repo, args.input, args.binary, args.command[1:])
    with open(
        args.receipt, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)
    ) as out:
        out.write(encode(record))


if __name__ == "__main__":
    main()
