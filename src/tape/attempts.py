"""Private test history. The host owns the archive and chooses the exact candidate."""

import re
from hashlib import sha256

from .auto_recall import _SENSITIVE
from .ci import NAME, REV, SHA

_FRAME = re.compile(r"^[\w./-]+\.py:\d+: in [\w<>.]+$")
_ERROR = re.compile(r"^E +[\w.]+(?:Error|Exception)(?:: .*)?$")


def excerpt(output):
    """Quote one pytest short traceback. Never synthesize an explanation."""
    if len(output) > 128_000:
        return None
    lines = output.splitlines()
    errors = [i for i, line in enumerate(lines) if _ERROR.fullmatch(line)]
    if len(errors) != 1:
        return None
    end = errors[0]
    frames = [i for i, line in enumerate(lines[:end]) if _FRAME.fullmatch(line)]
    # Do not splice frames from separate failures or omit intervening diagnostics.
    if not frames or frames != list(range(frames[0], end, 2)) or frames[-1] + 2 != end:
        return None
    if any(not lines[i + 1].startswith("    ") for i in frames):
        return None
    quote = []
    for i in sorted({frames[0], frames[-1]}):
        quote.extend(lines[i : i + 2])
    quote.append(lines[end])
    if any(not line.isprintable() or len(line) > 220 for line in quote):
        return None
    text = "\n".join(quote)
    if _SENSITIVE.search(text) or len(text) > 700:
        return None
    return text


def _key(revision, suite, patch_sha256):
    if (
        not REV.fullmatch(revision)
        or not NAME.fullmatch(suite)
        or not SHA.fullmatch(patch_sha256)
    ):
        raise ValueError("Expected a base revision, suite identifier and patch SHA-256")
    return {"revision": revision, "suite": suite, "patch": patch_sha256}


class Attempts:
    """Use a dedicated Memory per trusted project. Publication order determines latest."""

    def __init__(self, memory):
        self.memory = memory

    def record(self, revision, suite, patch, output, *, passed):
        if type(passed) is not bool or not patch:
            raise ValueError("Expected patch bytes and a boolean result")
        key = _key(revision, suite, sha256(patch).hexdigest())
        return self.memory.record_tool("test_attempt", key, output, success=passed)

    def previous(
        self, revision, suite, patch_sha256, *, before=None, include_excerpt=False
    ):
        key = _key(revision, suite, patch_sha256)
        stop = len(self.memory) if before is None else before
        if type(stop) is not int or not 0 <= stop <= len(self.memory):
            raise ValueError("Invalid exclusive turn bound")
        for i in reversed(range(stop)):
            state, events = self.memory[i]
            if (
                state != key
                or len(events) != 1
                or events[0]["action"] != "test_attempt"
            ):
                continue
            event = events[0]
            source = event["outcome"]
            hit = {
                "passed": event["success"],
                "source": {"turn": i, "sha256": source["sha256"]},
            }
            if include_excerpt and not hit["passed"]:
                quote = excerpt(self.memory.page_read(source["page_id"]))
                if quote:
                    hit["excerpt"] = quote
            return hit
        return None
