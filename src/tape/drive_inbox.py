"""Poll a single owner-selected ciphertext file. No network or recipient key."""

import os
import sqlite3
import stat
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import revisions
from .ci import MAX_BYTES
from .sealed import receive


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read(path, expected):
    # A syncing folder may swap or truncate a file between stat and open.
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as src:
        info = os.fstat(src.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or _stamp(info) != expected
            or info.st_size > MAX_BYTES
        ):
            raise ValueError
        data = src.read(MAX_BYTES + 1)
        if (
            len(data) != info.st_size
            or _stamp(os.fstat(src.fileno())) != expected
            or _stamp(path.lstat()) != expected
        ):
            raise OSError("Inbox changed during read")
    return data


class Inbox:
    def __init__(self, source, path, audience, minimum, cache, publisher):
        revisions.validate(audience, minimum)
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(publisher))
        if source.resolve() == path.resolve():
            raise ValueError("Use separate incoming and active paths")
        self.source = source
        self.path = path
        self.args = path, audience, minimum, cache, publisher
        self.last = None
        self.event = None

    def poll(self):
        """No busy retries or repeated status events for an unchanged file."""
        try:
            info = self.source.lstat()
        except FileNotFoundError:
            self.last = None
            return self._emit({"status": "waiting"})
        except OSError:
            self.last = None
            return self._emit({"status": "retrying"})
        stamp = _stamp(info)
        target = None
        try:
            try:
                target = _stamp(self.path.lstat())
            except FileNotFoundError:
                target = None
            if (stamp, target) == self.last:
                return None
            if not stat.S_ISREG(info.st_mode) or target and stamp[:2] == target[:2]:
                raise ValueError
            raw = _read(self.source, stamp)
            result = receive(raw, *self.args)
            self.last = stamp, _stamp(self.path.lstat())
            return self._emit({"status": "accepted", **result}, force=True)
        except (ValueError, TypeError, KeyError, InvalidSignature, RecursionError):
            self.last = stamp, target
            return self._emit({"status": "rejected"}, force=True)
        except (OSError, sqlite3.Error):
            self.last = None
            return self._emit({"status": "retrying"})

    def _emit(self, event, *, force=False):
        if not force and self.event == event:
            return None
        self.event = event
        return event

    def events(self, interval):
        if not 0.1 <= interval <= 3600:
            raise ValueError("Use a polling interval of 0.1 to 3600 seconds")
        while True:
            event = self.poll()
            if event:
                yield event
            time.sleep(interval)
