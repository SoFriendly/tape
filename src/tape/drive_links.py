"""A join link permits one pending request. It never grants membership."""

import hashlib
import re
import secrets
import time
from urllib.parse import urlsplit

from .drive_stream import certificate, hex_id, require


def parse(code):
    require(isinstance(code, str) and len(code) <= 2048)
    if code.startswith("https://"):
        url = urlsplit(code)
        require(url.hostname and not url.username and not url.password)
        code = url.fragment
    match = re.fullmatch(r"tape-join-v1\.([0-9a-f]{64})\.([0-9a-f]{64})", code)
    require(match)
    return match.groups()


def digest(token):
    return hashlib.sha256(bytes.fromhex(hex_id(token))).hexdigest()


def issue(node, stream):
    token = secrets.token_hex(32)
    with node.db(True) as db:
        p = node.profile(db, stream)
        require(p["host"] == node.device and p["endpoint"] == "iroh")
        db.execute("DELETE FROM joins WHERE expires <= ?", (time.time(),))
        db.execute(
            "INSERT INTO joins(id,stream,expires) VALUES (?,?,?)",
            (digest(token), stream, time.time() + 900),
        )
    return f"tape-join-v1.{node.device}.{token}"


def claim(node, peer, token, contact):
    """Bind first claim to the authenticated Iroh connection, even across retries."""
    require(certificate(contact)[1] == peer and peer != node.device)
    key = digest(token)
    with node.db(True) as db:
        row = db.execute("SELECT * FROM joins WHERE id=?", (key,)).fetchone()
        require(row and row["expires"] > time.time())
        p = node.profile(db, row["stream"])
        require(p["host"] == node.device and p["endpoint"] == "iroh")
        if row["device"] is None:
            db.execute(
                "UPDATE joins SET device=?,contact=? WHERE id=?", (peer, contact, key)
            )
        else:
            require(row["device"] == peer and row["contact"] == contact)
        if not row["approved"]:
            return {"pending": True}
        member = db.execute(
            "SELECT writable FROM members WHERE stream=? AND device=? AND active=1",
            (row["stream"], peer),
        ).fetchone()
        require(member)
        return {"invite": node.signed_invite(db, p, peer, bool(member[0]))}


def decide(node, stream, key, device, approve, collaborate=False):
    require(type(approve) is bool and type(collaborate) is bool)
    with node.db(True) as db:
        p = node.profile(db, stream)
        require(p["host"] == node.device)
        row = db.execute(
            "SELECT * FROM joins WHERE id=? AND stream=? AND approved=0",
            (hex_id(key), stream),
        ).fetchone()
        require(row and row["device"] == device)
        if not approve:
            db.execute("DELETE FROM joins WHERE id=?", (key,))
            return
        require(device and row["expires"] > time.time())
        node.grant(db, stream, row["contact"], collaborate)
        db.execute("UPDATE joins SET approved=1 WHERE id=?", (key,))
