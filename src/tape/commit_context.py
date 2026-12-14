"""Private local review of conversation immediately before a reported Git commit."""

import re
from collections import deque

_REVISION = re.compile(r"\b[0-9a-f]{7,64}\b", re.IGNORECASE)
_COMMAND = re.compile(r"\bgit[ \t]+commit\b")
_BANNER = re.compile(
    r"(?m)^\[(?:[^\s\]]+|detached HEAD) (?:\(root-commit\) )?([0-9a-f]{7,64})\] "
)


def revision(query):
    matches = referenced_revisions(query)
    if len(matches) != 1:
        raise ValueError(
            "Supply one commit ID or prefix of at least seven hexadecimal digits"
        )
    return matches.pop()


class BeforeCommit:
    """A paired output is a time anchor only. Never expose a command, subject or branch."""

    field = "before_commit"

    def __init__(self, prefix):
        self.prefix = prefix
        self.messages = deque(maxlen=5)
        self.last = None
        self.segment = None

    @staticmethod
    def scan_pair(command, output):
        if not _COMMAND.search(command):
            return ()
        # A failed, truncated or ambiguous attempt still ends this window.
        hashes = _BANNER.findall(output) if len(output) <= 262144 else []
        return (hashes[0] if len(hashes) == 1 else None,)

    def observe(self, row):
        src = row["source"]
        stamp = src["timestamp"]
        segment = (src["agent"], src["session"], row["state"]["segment"])
        if self.segment != segment or (self.last is not None and stamp < self.last):
            self.messages.clear()
        self.last = stamp
        self.segment = segment
        if hits := row.get("artifact_hits"):
            hit = hits[0] if len(hits) == 1 else None
            sha, count = hit if isinstance(hit, tuple) else (hit, None)
            if sha and (not self.prefix or compatible(sha, self.prefix)):
                for entry in self.messages:
                    seconds = stamp - entry["source"]["timestamp"]
                    if 0 <= seconds <= 300:
                        if self.field == "before_commit" and row.get("line_digest"):
                            entry["commit_report"] = {
                                "prefix": sha[:12],
                                "tool_line": src["turn"] + 1,
                                "tool_sha256": row["line_digest"],
                                "timestamp": stamp,
                                "limits": REPORT_LIMITS,
                            }
                        entry[self.field] = {
                            "reported": sha[:12] if count else sha,
                            **({"listed": count} if count else {}),
                            "line": src["turn"] + 1,
                            "seconds": round(seconds, 1),
                        }
            self.messages.clear()

    def annotate(self, entry):
        if not entry or self.segment[-1] is None:
            self.messages.clear()
        else:
            self.messages.append(entry)


_LOG = re.compile(r"\bGit[ \t]+log\b", re.IGNORECASE)
_ONELINE = re.compile(r"\bgit[ \t]+log[ \t]+(?:-[0-9]+[ \t]+)?--oneline\b")
_ROW = re.compile(r"^([0-9a-f]{7,64}) [^\r\n]+")


class BeforeListing(BeforeCommit):
    """One short block of history. First displayed revision only, never infer HEAD."""

    field = "before_listing"

    @staticmethod
    def scan_pair(command, output):
        if _COMMAND.search(command):
            return (None,)
        if len(command) > 262144:
            return (None,)
        logs = _LOG.findall(command)
        if not logs:
            return ()
        if len(logs) != 1 or not _ONELINE.search(command) or len(output) > 262144:
            return (None,)
        # Reject disjoint listings, duplicates and long histories.
        hashes = []
        last = None
        for i, line in enumerate(output.splitlines()):
            if match := _ROW.match(line):
                if (
                    (last is not None and i != last + 1)
                    or match[1] in hashes
                    or len(hashes) == 5
                ):
                    return (None,)
                hashes.append(match[1])
                last = i
        if not hashes:
            return (None,)
        return ((hashes[0], len(hashes)),)


REPORT_LIMITS = "Later terminal report only. Prefixes can collide. Repository, checkout, tested build and relation to the quote are unverified."


def validate_report(report, statement):
    from .paired_topics import _hex

    if (
        not isinstance(report, dict)
        or set(report) != {"prefix", "tool_line", "tool_sha256", "timestamp", "limits"}
        or report["limits"] != REPORT_LIMITS
        or not isinstance(report["prefix"], str)
        or not re.fullmatch(r"[a-f0-9]{7,12}", report["prefix"])
        or not _hex(report["tool_sha256"])
        or statement["agent"] not in ("codex", "claude")
        or type(report["tool_line"]) is not int
        or not statement["line"] < report["tool_line"] < 2**53
        or type(report["timestamp"]) not in (int, float)
        or not 0 <= report["timestamp"] < 253402300800
        or not 0 <= report["timestamp"] - statement["timestamp"] <= 300
    ):
        raise ValueError("Invalid commit report")


def referenced_revisions(text):
    return set(_REVISION.findall(text.casefold()))


def compatible(prefix, revision):
    return prefix.startswith(revision) or revision.startswith(prefix)
