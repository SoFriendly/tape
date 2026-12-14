"""Encrypted publisher checkpoints. No private keys, device grants or local paths."""

import io
import json
import sqlite3
from contextlib import closing, contextmanager

import zstandard

from .drive_stream import (
    MODES,
    SCHEMA,
    VERSION,
    _append,
    _check,
    _sign,
    encode,
    head,
    hex_id,
    require,
)

LIMIT = 64 * 1024 * 1024
MAX_BLOB = LIMIT + 1024 * 1024


def snapshot(node, stream, password):
    from pyrage import passphrase

    require(isinstance(password, str) and 16 <= len(password) <= 256)
    with node.db() as db:
        db.execute("BEGIN")
        p = node.profile(db, stream)
        require(node.device == p["host"])
        header = {
            "version": VERSION,
            "id": stream,
            "mode": p["mode"],
            "host": p["host"],
            "head": head(db, stream),
        }
        require(
            db.execute(
                "SELECT coalesce(sum(length(body)+1),0) FROM journal WHERE stream=?",
                (stream,),
            ).fetchone()[0]
            < LIMIT - 1024
        )
        raw = (
            encode(header | {"signature": _sign(node.key, "checkpoint", header)})
            + b"\n"
        )
        raw += b"".join(
            r[0] + b"\n"
            for r in db.execute(
                "SELECT body FROM journal WHERE stream=? ORDER BY seq", (stream,)
            )
        )
    require(len(raw) <= LIMIT)
    return passphrase.encrypt(zstandard.ZstdCompressor(level=6).compress(raw), password)


@contextmanager
def _checked(blob, password, publisher, stream):
    from pyrage import passphrase

    require(
        0 < len(blob) <= MAX_BLOB
        and isinstance(password, str)
        and 16 <= len(password) <= 256
    )
    compressed = passphrase.decrypt(blob, password)
    require(0 < zstandard.frame_content_size(compressed) <= LIMIT)
    lines = io.BytesIO(
        zstandard.ZstdDecompressor().decompress(compressed, allow_extra_data=False)
    )
    header = json.loads(lines.readline(4096))
    sig = header.pop("signature")
    require(
        set(header) == {"version", "id", "mode", "host", "head"}
        and header["mode"] in MODES
        and header["host"] == hex_id(publisher)
        and header["id"] == hex_id(stream)
        and header["version"] == VERSION
    )
    _check(publisher, "checkpoint", header, sig)
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SCHEMA)
        for line in lines:
            require(len(line) <= 68 * 1024)
            _append(db, header, json.loads(line))
        require(head(db, stream) == header["head"])
        yield db, header


def verify(blob, password, publisher, stream):
    with _checked(blob, password, publisher, stream) as (db, _):
        return [
            json.loads(row[0])
            for row in db.execute("SELECT body FROM journal ORDER BY seq")
        ]


def import_checkpoint(node, stream, blob, password, *, consent):
    """Verify independently before touching the active subscriber journal."""
    require(consent is True)
    with node.db() as db:
        initial = node.profile(db, stream)
        require(initial["host"] != node.device)
    with _checked(blob, password, initial["host"], stream) as (incoming, header):
        require(header["mode"] == initial["mode"])
        with node.db(True) as db:
            current = node.profile(db, stream)
            require(
                all(
                    current[k] == initial[k]
                    for k in ("host", "mode", "started", "folder", "scope")
                )
            )
            before = head(db, stream)[0]
            # Check every shared entry, including when the imported cart is older.
            existing = db.execute(
                "SELECT seq,hash,body FROM journal WHERE stream=? ORDER BY seq",
                (stream,),
            )
            added = 0
            for row in incoming.execute(
                "SELECT seq,hash,event,body FROM journal ORDER BY seq"
            ):
                seq, checksum, event, body = row
                if seq <= before:
                    prior = existing.fetchone()
                    require(prior and tuple(prior) == (seq, checksum, body))
                    continue
                db.execute(
                    "INSERT INTO journal VALUES (?,?,?,?,?)",
                    (stream, seq, checksum, event, body),
                )
                db.execute(
                    "DELETE FROM queue WHERE stream=? AND event=?", (stream, event)
                )
                added += 1
            latest = head(db, stream)
            if added:
                require(latest == header["head"])
            return {
                "imported": added,
                "sequence": latest[0],
                "checkpoint": header["head"][0],
            }


def read(args, parser):
    import getpass
    import sys

    if not sys.stdin.isatty():
        parser.error("Use an interactive terminal for the passphrase.")
    try:
        with args.archive.open("rb") as file:
            data = file.read(MAX_BLOB + 1)
        frames = verify(
            data,
            getpass.getpass("Checkpoint passphrase: "),
            args.publisher,
            args.stream,
        )
    except ImportError:
        parser.error("Install the team extra for encrypted checkpoints.")
    except Exception:  # noqa: BLE001 - keep the passphrase and contents out of errors
        parser.error("Could not decrypt or verify the complete stream.")
    for frame in frames:
        print(json.dumps(frame))
