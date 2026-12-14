"""Compare standalone lossless codecs on trusted local v4 snapshots.

The experimental encodings are only decoded in-process on our own output.
They are not supported archive formats.
"""

import argparse
import json
import lzma
import re
import struct
import subprocess
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from tape.campaign import dump
from tape.github_dense import decode

# These bytes cannot occur in valid UTF-8. The original JSON stays byte-exact.
HASH = re.compile(rb"(?<![a-z0-9])[0-9a-f]{40}(?![a-z0-9])")
NEWLINE = re.compile(rb"(?:\\r)?\\n")
SIZES = struct.Struct(">III")


def separate(raw):
    ids = {}
    literals = bytearray()
    steps = []
    last = 0

    def identifier(match):
        nonlocal last
        value = match[0]
        if value not in ids:
            ids[value] = len(ids)
            literals.extend(bytes.fromhex(value.decode()))
            return b"\xff"
        index = ids[value]
        steps.append(index - last)
        last = index
        return b"\xfe"

    text = HASH.sub(identifier, raw)
    flags = bytes(len(m[0]) == 4 for m in NEWLINE.finditer(text))
    body = text.replace(rb"\r\n", rb"\n")
    links = dump(steps).encode()
    sizes = SIZES.pack(len(literals), len(links), len(flags))
    return sizes + literals, links + flags + body


def merge(prefix, data):
    size, links, flags = SIZES.unpack_from(prefix)
    literals = prefix[SIZES.size :]
    if len(literals) != size or size % 20:
        raise ValueError("Invalid ID stream")
    steps = iter(json.loads(data[:links]))
    endings = iter(data[links : links + flags])
    ids = []
    last = 0

    def restore(match):
        nonlocal last
        if match[0] == b"\xff":
            start = len(ids) * 20
            ids.append(literals[start : start + 20].hex().encode())
            return ids[-1]
        if match[0] == b"\xfe":
            last += next(steps)
            return ids[last]
        return rb"\r\n" if next(endings) else rb"\n"

    raw = re.sub(rb"\xff|\xfe|\\n", restore, data[links + flags :])
    if len(ids) * 20 != size or list(steps) or list(endings):
        raise ValueError("Unused side information")
    return raw


def measure(path, brotli):
    import pyppmd

    source = path.read_bytes()
    rows = decode(source)
    raw = lzma.decompress(source[40:])
    results = {}

    def trial(label, encode, decompress, split):
        start = perf_counter()
        prefix, body = separate(raw) if split else (b"", raw)
        # Fixed 8-byte format tag and 32-byte ordered record checksum like v4.
        package = label.encode().ljust(8) + source[8:40] + prefix + encode(body)
        written = perf_counter()
        data = package[40:]
        if split:
            n = SIZES.size + SIZES.unpack_from(data)[0]
            restored = merge(data[:n], decompress(data[n:]))
        else:
            restored = decompress(data)
        elapsed = perf_counter() - written
        if restored != raw:
            raise ValueError("Column stream mismatch")
        results[label] = {
            "bytes": len(package),
            "encode_seconds": written - start,
            "decode_seconds": elapsed,
            "exact_column_bytes": True,
        }

    if brotli:

        def run(data, *flags):
            return subprocess.run(
                ["brotli", "-c", *flags], input=data, capture_output=True, check=True
            ).stdout

        trial(
            "brotli11",
            lambda d: run(d, "-q", "11", "-w", "24"),
            lambda d: run(d, "-d"),
            False,
        )

    trial(
        "splitXZ",
        lambda d: lzma.compress(
            d,
            filters=[
                {"id": lzma.FILTER_LZMA2, "preset": 6, "pb": 0, "dict_size": 1 << 25}
            ],
        ),
        lzma.decompress,
        True,
    )
    for split, order, memory in [(False, 12, 256), (True, 12, 256), (True, 12, 512)]:
        options = {"max_order": order, "mem_size": memory << 20, "variant": "I"}
        trial(
            ("S" if split else "P") + str(order) + "_" + str(memory),
            lambda d, opts=options: pyppmd.compress(d, **opts),
            lambda d, opts=options: pyppmd.decompress(d, **opts),
            split,
        )
    return {
        "source_sha256": sha256(source).hexdigest(),
        "records": len(rows),
        "column_sha256": sha256(raw).hexdigest(),
        "column_bytes": len(raw),
        "v4_bytes": len(source),
        "trials": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path, nargs="+")
    parser.add_argument("--brotli", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps({p.name: measure(p, args.brotli) for p in args.archives}, indent=2)
    )
