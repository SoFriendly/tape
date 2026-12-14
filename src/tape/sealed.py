"""Publisher-signed age bundles for approved team findings."""

import json
from hashlib import sha256
from pathlib import Path

import pyrage
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pyrage import x25519

from . import revisions
from .ci import MAX_BYTES, bounded, save
from .review import Findings, _canonical, archive_bytes

_MAGIC = b"TAPE-SEALED-1\n"


def plan(archive, audience, revision, recipients):
    revisions.validate(audience, revision)
    if not 1 <= len(recipients) <= 32:
        raise ValueError("Select 1 to 32 recipients")
    try:
        members = sorted(str(x25519.Recipient.from_str(r)) for r in recipients)
    except (pyrage.RecipientError, TypeError):
        raise ValueError("Invalid age recipient") from None
    if len(set(members)) != len(members):
        raise ValueError("Duplicate recipient")
    card = {
        "audience": audience,
        "revision": revision,
        "recipients": members,
        "findings": Findings.from_bytes(
            bounded(archive), audience, rebuilding=True
        ).rows,
    }
    return {**card, "approval": sha256(_canonical(card)).hexdigest()}


def seal(archive, audience, revision, recipients, *, approval, key, output):
    card = plan(archive, audience, revision, recipients)
    if card["approval"] != approval:
        raise ValueError("Release changed. Review recipients and findings again.")
    # Never forward unrelated tables, deleted records or trailing bytes.
    data = archive_bytes(card["findings"], audience)
    ciphertext = pyrage.encrypt(
        data, [x25519.Recipient.from_str(r) for r in card["recipients"]]
    )
    spec = {
        "kind": "sealed-findings",
        "version": 1,
        "audience": audience,
        "revision": revision,
        "sha256": sha256(ciphertext).hexdigest(),
    }
    return _package(key, spec, ciphertext, output)


def withdraw(audience, revision, *, key, output):
    """Signed empty replacement. No recipient identity or old content required."""
    revisions.validate(audience, revision)
    spec = {
        "kind": "sealed-findings",
        "version": 1,
        "audience": audience,
        "revision": revision,
        "withdrawn": True,
    }
    return _package(key, spec, b"", output)


def _package(key, spec, ciphertext, output):
    header = _canonical(json.loads(revisions.sign(key, spec)))
    bundle = _MAGIC + header + b"\n" + ciphertext
    if len(header) > 4096 or len(bundle) > MAX_BYTES:
        raise ValueError("Oversized release")
    save(output, bundle)
    return sha256(bundle).hexdigest()


def _verify(bundle, key, audience, minimum):
    if len(bundle) > MAX_BYTES:
        raise ValueError("Oversized release")
    end = bundle.index(b"\n", len(_MAGIC), len(_MAGIC) + 4097)
    header = bundle[len(_MAGIC) : end]
    signed = json.loads(header)
    if (
        not bundle.startswith(_MAGIC)
        or not isinstance(signed, dict)
        or set(signed) != {"payload", "signature"}
        or not all(isinstance(item, str) for item in signed.values())
        or _canonical(signed) != header
    ):
        raise ValueError("Malformed release")
    payload = signed["payload"]
    key.verify(bytes.fromhex(signed["signature"]), payload.encode())
    spec = json.loads(payload)
    revision = spec["revision"]
    revisions.validate(audience, revision)
    ciphertext = bundle[end + 1 :]
    expected = {
        "kind": "sealed-findings",
        "version": 1,
        "audience": audience,
        "revision": revision,
        "sha256": sha256(ciphertext).hexdigest(),
    }
    if not ciphertext:
        del expected["sha256"]
        expected["withdrawn"] = True
    if revision < minimum or payload != json.dumps(expected, sort_keys=True):
        raise ValueError("Invalid release")
    return revision, payload, ciphertext


def receive(bundle, path, audience, minimum, cache, publisher):
    """Activate authenticated ciphertext locally. No recipient credentials required."""
    import fcntl
    import os
    from tempfile import TemporaryDirectory

    revisions.validate(audience, minimum)
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(publisher))
    revision, payload, _ = _verify(bundle, key, audience, minimum)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(
        os.open(
            path.with_name("." + path.name + ".lock"),
            os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW,
            0o600,
        ),
        "wb",
    ) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("Expected a regular destination")
        if path.exists():
            existing = bounded(path)
            prior, previous, _ = _verify(existing, key, audience, 1)
            if prior > revision or (prior == revision and previous != payload):
                raise ValueError("Stale or conflicting release")
            if existing == bundle:
                revisions.remember(cache, key, audience, revision, payload)
                return {
                    "revision": revision,
                    "sha256": sha256(bundle).hexdigest(),
                    "changed": False,
                }
        with TemporaryDirectory(dir=path.parent) as tmp:
            staged = Path(tmp) / "release"
            with staged.open("xb") as dst:
                os.fchmod(dst.fileno(), 0o600)
                dst.write(bundle)
                dst.flush()
                os.fsync(dst.fileno())
            # A failed rename after this point must not let the reader serve old data.
            revisions.remember(cache, key, audience, revision, payload)
            os.replace(staged, path)
    return {"revision": revision, "sha256": sha256(bundle).hexdigest(), "changed": True}


class Reader:
    def __init__(self, path, audience, minimum, cache, publisher, identity):
        revisions.validate(audience, minimum)
        self.path, self.audience, self.minimum, self.cache = (
            path,
            audience,
            minimum,
            cache,
        )
        try:
            self.key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(publisher))
            self.identity = x25519.Identity.from_str(identity.strip())
        except (pyrage.IdentityError, ValueError, TypeError):
            raise ValueError("Invalid publisher or recipient credentials") from None

    def evidence(self, question):
        return self.current().evidence(question)

    def current(self):
        try:
            return self._read()
        except Exception:  # noqa: BLE001 - sanitize errors crossing the MCP boundary
            # MCP callers must not receive key material or parser diagnostics.
            raise ValueError("Team release unavailable") from None

    def _read(self):
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("Expected a regular file")
        bundle = bounded(self.path)
        revision, payload, ciphertext = _verify(
            bundle, self.key, self.audience, self.minimum
        )
        # Even removed recipients should remember that the older release expired.
        args = self.cache, self.key, self.audience, revision, payload
        revisions.remember(*args)
        if not ciphertext:
            return Findings(
                [],
                None,
                release={
                    "revision": revision,
                    "bundle_sha256": sha256(bundle).hexdigest(),
                    "withdrawn": True,
                },
            )
        data = pyrage.decrypt(ciphertext, [self.identity])
        snapshot = Findings.from_bytes(data, self.audience)
        revisions.remember(*args)
        return Findings(
            snapshot.rows,
            snapshot.digest,
            release={"revision": revision, "bundle_sha256": sha256(bundle).hexdigest()},
        )
