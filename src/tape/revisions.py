"""Signed release ordering for reviewed findings. State belongs outside the checkout."""

import json
import sqlite3
from contextlib import closing
from hashlib import sha256


def validate(audience, revision):
    if not isinstance(audience, str) or not audience or len(audience) > 256:
        raise ValueError("Expected a nonempty bounded audience")
    if type(revision) is not int or not 1 <= revision < 2**63:
        raise ValueError("Expected a positive revision")


def remember(cache, key, audience, revision, payload):
    """Accept legacy revision zero only until a signed numbered release is seen."""
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    publisher = key.public_bytes_raw()
    fingerprint = sha256(payload.encode()).digest()
    with closing(sqlite3.connect(cache / "review-revisions.sqlite3")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS releases(
            publisher BLOB, audience TEXT, revision INTEGER, fingerprint BLOB,
            PRIMARY KEY(publisher,audience))""")
        previous = db.execute(
            "SELECT revision,fingerprint FROM releases WHERE publisher=? AND audience=?",
            (publisher, audience),
        ).fetchone()
        if previous and (
            revision < previous[0]
            or (revision == previous[0] and fingerprint != previous[1])
        ):
            raise ValueError("Stale or conflicting reviewed release")
        if revision and (not previous or revision > previous[0]):
            db.execute(
                "INSERT OR REPLACE INTO releases VALUES(?,?,?,?)",
                (publisher, audience, revision, fingerprint),
            )


def sign(key, spec):
    payload = json.dumps(spec, sort_keys=True)
    return json.dumps(
        {"payload": payload, "signature": key.sign(payload.encode()).hex()}, indent=2
    )


def release(key, audience, revision, *, archive=None, url=None):
    """No archive means an explicit withdrawal of the entire snapshot."""
    from .review import Findings, archive_bytes
    from .team import check_url

    validate(audience, revision)
    spec = {
        "version": 2,
        "kind": "findings",
        "audience": audience,
        "revision": revision,
    }
    if archive is None and url is None:
        spec["withdrawn"] = True
    elif archive is not None and url is not None:
        check_url(url)
        staged = Findings.load(archive, audience)
        # A valid SQLite view can still hide unrelated data in free pages
        # or trailing bytes. Sign only an exact, freshly built set of cards.
        if sha256(archive_bytes(staged.rows, audience)).hexdigest() != staged.digest:
            raise ValueError("Rebuild the reviewed findings before signing")
        spec.update(url=url, sha256=staged.digest)
    else:
        raise ValueError("Supply both archive and URL, or explicitly withdraw")
    return sign(key, spec)
