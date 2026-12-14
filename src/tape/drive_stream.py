"""Local project subscriptions. Only signed events and receipts cross the wire."""

import base64
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.x509.oid import NameOID

from . import catalog, transcripts
from .peer import digest, encode
from .personal import _identity

VERSION = "tape-drive/1"
ZERO = "0" * 64
MODES = {
    "curated": {"finding"},
    "automatic": {"finding", "check", "attempt"},
    "conversation": {"finding", "check", "attempt", "turn"},
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS delivered(
 token TEXT PRIMARY KEY, created REAL);
CREATE TABLE IF NOT EXISTS joins(
 id TEXT PRIMARY KEY, stream TEXT, expires REAL, device TEXT, contact TEXT,
 approved INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS streams(
 id TEXT PRIMARY KEY, scope TEXT, root TEXT, label TEXT, mode TEXT,
 host TEXT, certificate TEXT, writable INTEGER, active INTEGER, started REAL,
 endpoint TEXT, last_ok REAL, status TEXT, folder TEXT);
CREATE TABLE IF NOT EXISTS members(
 stream TEXT, device TEXT, certificate TEXT, writable INTEGER, active INTEGER,
 PRIMARY KEY(stream,device));
CREATE TABLE IF NOT EXISTS renewals(
 stream TEXT, device TEXT, generation TEXT NOT NULL, PRIMARY KEY(stream,device));
CREATE TABLE IF NOT EXISTS queue(
 seq INTEGER PRIMARY KEY,stream TEXT,event TEXT UNIQUE,body BLOB);
CREATE TABLE IF NOT EXISTS journal(
 stream TEXT,seq INTEGER,hash TEXT,event TEXT UNIQUE,body BLOB,
 PRIMARY KEY(stream,seq));
CREATE TABLE IF NOT EXISTS progress(
 stream TEXT PRIMARY KEY,role_id INTEGER,checksum TEXT);
CREATE TABLE IF NOT EXISTS sources(
 stream TEXT,source TEXT,event TEXT,PRIMARY KEY(stream,source));
"""


def require(test):
    if not test:
        raise ValueError("Invalid subscription, permission or history")


def hex_id(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value))
    return value


def _renewal(db, stream, device):
    """Original grants stay wire-compatible until the first revocation."""
    row = db.execute(
        "SELECT generation FROM renewals WHERE stream=? AND device=?", (stream, device)
    ).fetchone()
    return {"generation": hex_id(row[0])} if row else {}


def public(key):
    return key.public_key().public_bytes_raw().hex()


def certificate(text):
    require(isinstance(text, str) and len(text) < 2048)
    cert = x509.load_der_x509_certificate(base64.b64decode(text, validate=True))
    peer = cert.public_key()
    require(isinstance(peer, Ed25519PublicKey))
    peer.verify(cert.signature, cert.tbs_certificate_bytes)
    return cert, peer.public_bytes_raw().hex()


def _sign(key, domain, value):
    return key.sign(encode([VERSION, domain, value])).hex()


def _check(peer, domain, value, sig):
    require(isinstance(sig, str) and len(sig) == 128)
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(hex_id(peer))).verify(
        bytes.fromhex(sig), encode([VERSION, domain, value])
    )


def _private(path):
    require(
        not path.is_symlink()
        and path.is_file()
        and path.stat().st_uid == os.getuid()
        and not path.stat().st_mode & 0o077
    )


def _credentials(directory):
    import fcntl

    path = directory / "identity.pem"
    with os.fdopen(
        os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+b"
    ) as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        _private(path)
        raw = f.read()
        if not raw:
            key = Ed25519PrivateKey.generate()
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, public(key))])
            now = datetime.now(UTC)
            cert = (
                x509.CertificateBuilder()
                .subject_name(name)
                .issuer_name(name)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5))
                .not_valid_after(now + timedelta(days=1825))
                .add_extension(
                    x509.BasicConstraints(ca=False, path_length=None), critical=True
                )
                .add_extension(
                    x509.SubjectAlternativeName([x509.DNSName("drive.tape.invalid")]),
                    critical=False,
                )
                .sign(key, None)
            )
            raw = cert.public_bytes(ser.Encoding.PEM) + key.private_bytes(
                ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()
            )
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
    cert = x509.load_pem_x509_certificate(raw)
    key = ser.load_pem_private_key(
        raw[raw.index(b"-----BEGIN PRIVATE KEY") :], password=None
    )
    require(cert.public_key().public_bytes_raw().hex() == public(key))
    return key, base64.b64encode(cert.public_bytes(ser.Encoding.DER)).decode()


def validate_event(event, stream, mode):
    require(
        set(event)
        == {
            "stream",
            "author",
            "source",
            "kind",
            "observed",
            "agent",
            "text",
            "conditions",
            "supersedes",
            "signature",
        }
    )
    require(event["stream"] == stream and event["kind"] in MODES[mode])
    require(
        type(event["observed"]) in (float, int)
        and 0 <= event["observed"] < 253402300800
    )
    _identity(event["agent"])
    hex_id(event["source"])
    if event["supersedes"] is not None:
        hex_id(event["supersedes"])
    conditions = event["conditions"]
    require(isinstance(conditions, dict) and len(conditions) <= 12)
    for name, val in conditions.items():
        _identity(name)
        if name == "edits":
            require(
                event["kind"] == "attempt"
                and isinstance(val, str)
                and re.fullmatch(r"[a-f0-9]{32}(?:\.[a-f0-9]{32}){0,63}", val)
            )
            continue
        require(
            isinstance(val, str)
            and 0 < len(val) <= 160
            and val.isprintable()
            and val == transcripts.redact(val)
        )
    text = event["text"]
    require(isinstance(text, str) and text.strip() and text == transcripts.redact(text))
    require(len(encode(event)) <= 65536)
    _check(
        event["author"],
        "event",
        {k: v for k, v in event.items() if k != "signature"},
        event["signature"],
    )


def head(db, stream):
    row = db.execute(
        "SELECT seq,hash FROM journal WHERE stream=? ORDER BY seq DESC LIMIT 1",
        (stream,),
    ).fetchone()
    return list(row) if row else [0, ZERO]


def _append(db, profile, frame):
    stream = profile["id"]
    seq, previous = head(db, stream)
    require(set(frame) == {"seq", "previous", "event", "receipt"})
    require(frame["seq"] == seq + 1 and frame["previous"] == previous)
    event = frame["event"]
    validate_event(event, stream, profile["mode"])
    _check(
        profile["host"],
        "receipt",
        [stream, seq + 1, previous, digest(event)],
        frame["receipt"],
    )
    if target := event["supersedes"]:
        prior = db.execute(
            "SELECT body FROM journal WHERE stream=? AND event=?", (stream, target)
        ).fetchone()
        require(prior and json.loads(prior[0])["event"]["author"] == event["author"])
    db.execute(
        "INSERT INTO journal VALUES (?,?,?,?,?)",
        (stream, seq + 1, digest(frame), digest(event), encode(frame)),
    )


def _sequence(db, profile, key, event):
    stream = profile["id"]
    require(public(key) == profile["host"])
    if db.execute(
        "SELECT 1 FROM journal WHERE stream=? AND event=?", (stream, digest(event))
    ).fetchone():
        return
    seq, previous = head(db, stream)
    _append(
        db,
        profile,
        {
            "seq": seq + 1,
            "previous": previous,
            "event": event,
            "receipt": _sign(
                key, "receipt", [stream, seq + 1, previous, digest(event)]
            ),
        },
    )


class Node:
    """One device identity. The publisher orders submissions without rewriting attribution."""

    def __init__(self, home):
        self.home = Path(home)
        self.base = self.home / "subscriptions"
        self.base.mkdir(mode=0o700, exist_ok=True)
        require(
            self.base.resolve() == self.base
            and self.base.stat().st_uid == os.getuid()
            and not self.base.stat().st_mode & 0o077
        )
        self.pem = self.base / "identity.pem"
        self.store = self.base / "streams.sqlite"
        self.key, self.contact = _credentials(self.base)
        self.device = public(self.key)
        os.close(os.open(self.store, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
        with self.db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def db(self, write=False):
        _private(self.store)
        with closing(sqlite3.connect(self.store, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def binding(self, scope):
        root = Path(catalog.projects(self.home)[_identity(scope)])
        require(
            root.is_absolute()
            and root.is_dir()
            and root.resolve() == root
            and not self.home.is_relative_to(root)
        )
        return str(root)

    def folder(self, root):
        info = Path(root).stat()
        return digest(
            [root, info.st_dev, info.st_ino, getattr(info, "st_birthtime", None)]
        )

    def profile(self, db, stream):
        p = db.execute(
            "SELECT * FROM streams WHERE id=? AND active=1", (hex_id(stream),)
        ).fetchone()
        require(
            p
            and self.binding(p["scope"]) == p["root"]
            and self.folder(p["root"]) == p["folder"]
        )
        return p

    def _create(
        self, stream, scope, label, mode, contact, writable, endpoint, generation=None
    ):
        require(mode in MODES and type(writable) is bool)
        _, host = certificate(contact)
        root = self.binding(scope)
        if endpoint is not None and endpoint != "iroh":
            from .drive_transport import address

            address(endpoint)
        with self.db(True) as db:
            if host == self.device:
                require(
                    all(
                        r[0] == endpoint
                        for r in db.execute(
                            "SELECT endpoint FROM streams WHERE active=1 AND host=?",
                            (host,),
                        )
                    )
                )
            old = db.execute("SELECT * FROM streams WHERE id=?", (stream,)).fetchone()
            if host != self.device:
                if generation is not None:
                    db.execute(
                        "INSERT OR REPLACE INTO renewals VALUES(?,?,?)",
                        (stream, self.device, hex_id(generation)),
                    )
                else:
                    require(not _renewal(db, stream, self.device))
            if old:
                # A local unsubscribe can be reversed explicitly, without attaching the
                # retained log to a different folder or accepting a different publisher.
                require(
                    not old["active"]
                    and host != self.device
                    and old["host"] == host
                    and old["scope"] == scope
                    and old["mode"] == mode
                    and old["label"] == label
                    and old["folder"] == self.folder(root)
                )
                db.execute(
                    "UPDATE streams SET active=1,started=?,writable=?,endpoint=?,last_ok=NULL,status='waiting' WHERE id=?",
                    (time.time(), writable, endpoint, stream),
                )
                return stream
            db.execute(
                "INSERT INTO streams VALUES (?,?,?,?,?,?,?,?,1,?,?,NULL,'waiting',?)",
                (
                    hex_id(stream),
                    scope,
                    root,
                    _identity(label),
                    mode,
                    host,
                    contact,
                    writable,
                    time.time(),
                    endpoint,
                    self.folder(root),
                ),
            )
        return stream

    def create(self, scope, label, mode, *, consent, endpoint=None):
        require(consent is True)
        return self._create(
            secrets.token_hex(32), scope, label, mode, self.contact, True, endpoint
        )

    def invite(self, stream, contact, *, collaborate=False, consent):
        require(consent is True and type(collaborate) is bool)
        _, peer = certificate(contact)
        with self.db(True) as db:
            p = self.profile(db, stream)
            require(p["host"] == self.device and peer != self.device)
            self.grant(db, stream, contact, collaborate)
            return self.signed_invite(db, p, peer, collaborate)

    def grant(self, db, stream, contact, collaborate):
        _, peer = certificate(contact)
        require(peer != self.device and type(collaborate) is bool)
        current = db.execute(
            "SELECT writable,active FROM members WHERE stream=? AND device=?",
            (stream, peer),
        ).fetchone()
        if current and not current["active"]:
            db.execute(
                "INSERT OR REPLACE INTO renewals VALUES(?,?,?)",
                (stream, peer, secrets.token_hex(32)),
            )
        else:
            require(not current or current[0] == collaborate)
        db.execute(
            """INSERT INTO members VALUES(?,?,?,?,1)
            ON CONFLICT(stream,device) DO UPDATE SET certificate=excluded.certificate,
            writable=excluded.writable,active=1""",
            (stream, peer, contact, collaborate),
        )

    def signed_invite(self, db, p, peer, collaborate):
        stream = p["id"]
        invitation = {
            "version": VERSION,
            "stream": stream,
            "host": self.contact,
            "recipient": peer,
            "endpoint": p["endpoint"],
            "label": p["label"],
            "mode": p["mode"],
            "collaborate": collaborate,
            **_renewal(db, stream, peer),
        }
        return invitation | {"signature": _sign(self.key, "invite", invitation)}

    def inspect(self, invite):
        value = invite.copy()
        sig = value.pop("signature")
        if value.get("endpoint") not in (None, "iroh"):
            from .drive_transport import address

            address(value["endpoint"])
        require(
            set(value) - {"endpoint", "generation"}
            == {
                "version",
                "stream",
                "host",
                "recipient",
                "label",
                "mode",
                "collaborate",
            }
        )
        _, host = certificate(value["host"])
        _check(host, "invite", value, sig)
        require(
            value["version"] == VERSION
            and value["recipient"] == self.device
            and host != self.device
        )
        if "generation" in value:
            hex_id(value["generation"])
        hex_id(value["stream"])
        _identity(value["label"])
        require(value["mode"] in MODES and type(value["collaborate"]) is bool)
        return value | {"publisher": host}

    def subscribe(
        self, scope, invite, endpoint, *, publisher, consent, contribute=False
    ):
        value = self.inspect(invite)
        require(
            consent is True
            and value["publisher"] == publisher
            and type(contribute) is bool
        )
        require((endpoint == "iroh") == (value.get("endpoint") == "iroh"))
        require(not contribute or value["collaborate"])
        return self._create(
            value["stream"],
            scope,
            value["label"],
            value["mode"],
            value["host"],
            contribute,
            endpoint,
            value.get("generation"),
        )

    def revoke(self, stream, device):
        with self.db(True) as db:
            p = self.profile(db, stream)
            require(p["host"] == self.device)
            require(
                db.execute(
                    "UPDATE members SET active=0 WHERE stream=? AND device=? AND active=1",
                    (stream, hex_id(device)),
                ).rowcount
                == 1
            )

            db.execute(
                "DELETE FROM joins WHERE stream=? AND device=?", (stream, device)
            )

    def leave(self, stream):
        with self.db(True) as db:
            require(
                db.execute(
                    "UPDATE streams SET active=0 WHERE id=? AND active=1",
                    (hex_id(stream),),
                ).rowcount
                == 1
            )
            db.execute("DELETE FROM joins WHERE stream=?", (stream,))
            db.execute("DELETE FROM queue WHERE stream=?", (stream,))
            db.execute("UPDATE members SET active=0 WHERE stream=?", (stream,))

    def source_id(self, stream, source):
        return hmac.digest(
            self.key.private_bytes_raw(), encode([VERSION, stream, source]), "sha256"
        ).hex()

    def publish(
        self,
        stream,
        *,
        kind,
        source,
        agent,
        text,
        observed,
        conditions=None,
        supersedes=None,
        capture_started=None,
    ):
        with self.db(True) as db:
            p = self.profile(db, stream)
            require(p["writable"])
            if capture_started is not None:
                require(p["started"] == capture_started and observed >= capture_started)
            value = {
                "stream": stream,
                "kind": kind,
                "source": self.source_id(stream, source),
                "agent": agent,
                "author": self.device,
                "text": transcripts.redact(text),
                "observed": observed,
                "conditions": conditions or {},
                "supersedes": supersedes,
            }
            event = value | {"signature": _sign(self.key, "event", value)}
            validate_event(event, stream, p["mode"])
            event_id = digest(event)
            prior = db.execute(
                "SELECT event FROM sources WHERE stream=? AND source=?",
                (stream, value["source"]),
            ).fetchone()
            if prior:
                require(prior[0] == event_id)
                return event_id
            if supersedes:
                old = db.execute(
                    "SELECT body FROM journal WHERE stream=? AND event=?",
                    (stream, supersedes),
                ).fetchone()
                require(old and json.loads(old[0])["event"]["author"] == self.device)
            if p["host"] == self.device:
                _sequence(db, p, self.key, event)
            else:
                db.execute(
                    "INSERT INTO queue(stream,event,body) VALUES(?,?,?)",
                    (stream, event_id, encode(event)),
                )
            db.execute(
                "INSERT INTO sources VALUES(?,?,?)", (stream, value["source"], event_id)
            )
            return event_id

    def activity(self, stream, after=0, limit=50):
        require(
            type(after) is int
            and after >= 0
            and type(limit) is int
            and 1 <= limit <= 128
        )
        with self.db() as db:
            self.profile(db, stream)
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT body FROM journal WHERE stream=? AND seq>? ORDER BY seq LIMIT ?",
                    (stream, after, limit),
                )
            ]

    def request(self, stream):
        with self.db() as db:
            db.execute("BEGIN")
            p = self.profile(db, stream)
            require(p["host"] != self.device)
            pending = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT body FROM queue WHERE stream=? ORDER BY seq LIMIT 8",
                    (stream,),
                )
            ]
            return {
                "stream": stream,
                "cursor": head(db, stream),
                "events": pending,
                **_renewal(db, stream, self.device),
            }

    def exchange(self, device, request):
        """The transport supplies the verified peer identity, never the request."""
        stream = request["stream"]
        with self.db(bool(request.get("events"))) as db:
            if not request.get("events"):
                db.execute("BEGIN")
            p = self.profile(db, stream)
            require(p["host"] == self.device)
            grant = db.execute(
                "SELECT writable FROM members WHERE stream=? AND device=? AND active=1",
                (stream, hex_id(device)),
            ).fetchone()
            renewal = _renewal(db, stream, device)
            require(
                grant
                and set(request) == {"stream", "cursor", "events", *renewal}
                and request.get("generation") == renewal.get("generation")
            )
            seq, prev = request["cursor"]
            require(type(seq) is int and 0 <= seq < 2**63 and hex_id(prev))
            anchor = db.execute(
                "SELECT hash FROM journal WHERE stream=? AND seq=?", (stream, seq)
            ).fetchone()
            require((seq == 0 and prev == ZERO) or (anchor and anchor[0] == prev))
            events = request["events"]
            require(isinstance(events, list) and len(events) <= 8)
            for event in events:
                require(grant[0] and event["author"] == device)
                _sequence(db, p, self.key, event)
            frames = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT body FROM journal WHERE stream=? AND seq>? ORDER BY seq LIMIT 8",
                    (stream, seq),
                )
            ]
            return {
                "stream": stream,
                "cursor": request["cursor"],
                "frames": frames,
                **renewal,
                "head": head(db, stream),
            }

    def accept(self, stream, response):
        with self.db(True) as db:
            p = self.profile(db, stream)
            require(
                p["host"] != self.device
                and response["stream"] == stream
                and response["cursor"] == head(db, stream)
                and response.get("generation")
                == _renewal(db, stream, self.device).get("generation")
            )
            frames = response["frames"]
            require(isinstance(frames, list) and len(frames) <= 8)
            for frame in frames:
                _append(db, p, frame)
                db.execute(
                    "DELETE FROM queue WHERE stream=? AND event=?",
                    (stream, digest(frame["event"])),
                )
            cursor = head(db, stream)
            require(
                response["head"] == cursor
                or (len(frames) == 8 and response["head"][0] > cursor[0])
            )
            db.execute(
                "UPDATE streams SET last_ok=?,status='connected' WHERE id=?",
                (time.time(), stream),
            )
            return cursor != response["head"] or bool(
                db.execute("SELECT 1 FROM queue WHERE stream=?", (stream,)).fetchone()
            )
