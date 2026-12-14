"""Private path and time joins between watched sidecars and session outputs."""

import os
import re
import stat
from hashlib import sha256
from pathlib import Path

from . import camera_watch
from .artifact_context import _PATH, WINDOW
from .bench_evidence import norm
from .peer import digest
from .recorder import session


class RecordingIndex:
    """Only the latest available recording in this exact project can be a lead."""

    def __init__(self, home, scope):
        root, key = camera_watch._binding(home, scope)
        if not root.is_dir():
            raise ValueError("Recording directory offline")
        with session(home / "camera-history", key) as reader:
            tape = reader.memory
            latest = {}
            for i in range(len(tape) - 1, -1, -1):
                event = tape[i][0]
                latest.setdefault(event["slot"], (i, event["record"]))
        self.paths = {}
        self.records = {}
        for path in root.glob("*.json"):
            slot = digest([key, path.name])
            turn, record = latest.get(slot, (None, None))
            if not record or not path.name.isprintable():
                continue
            try:
                if (
                    path.resolve() != path
                    or not path.is_file()
                    or path.stat().st_size > 2**20
                ):
                    continue
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as f:
                    stamp = os.fstat(f.fileno())
                    if not stat.S_ISREG(stamp.st_mode):
                        continue
                    raw = f.read(2**20 + 1)
                if (
                    sha256(raw).hexdigest() != record["sidecar_sha256"]
                    or not os.path.samestat(stamp, path.lstat())
                    or stamp.st_mtime_ns != path.lstat().st_mtime_ns
                ):
                    continue
            except (OSError, RuntimeError):
                continue
            self.records[slot] = (
                turn,
                path.name,
                stamp.st_mtime,
                record["serial_mentions"],
            )
            for label in (path.name, path.stem):
                relative = str(Path(root.name) / label)
                if _PATH.fullmatch(relative):
                    self.paths.setdefault(relative, set()).add(slot)

    def scan(self, text):
        if len(text) > 262144:
            return ()
        return sorted(
            {
                slot
                for match in _PATH.finditer(text)
                if len(slots := self.paths.get(match[1], ())) == 1
                for slot in slots
            }
        )


class Followups:
    """Consume all recent tool mentions on the next user turn, including hidden turns."""

    def __init__(self, index):
        self.index = index
        self.pending = {}
        self.segment = None
        self.last = None

    def observe(self, row):
        source = row["source"]
        stamp = source["timestamp"]
        segment = (source["agent"], source["session"], row["state"]["segment"])
        if self.segment != segment or (self.last is not None and stamp < self.last):
            self.pending.clear()
        self.segment = segment
        self.last = stamp
        self.pending = {k: v for k, v in self.pending.items() if stamp - v[0] <= WINDOW}
        for slot in row.get("artifact_hits", ()):
            _, _, modified, _ = self.index.records[slot]
            if segment[-1] is not None and abs(stamp - modified) <= WINDOW:
                self.pending[slot] = (stamp, source["turn"] + 1, row["line_digest"])

    def annotate(self, entry):
        pending, self.pending = self.pending, {}
        if entry is None or not pending or len(pending) > 20:
            return
        leads = []
        for slot, (stamp, line, line_hash) in pending.items():
            turn, name, modified, labels = self.index.records[slot]
            leads.append(
                {
                    "name": name,
                    "serial_mentions": labels,
                    "turn": turn,
                    "line": line,
                    "tool_sha256": line_hash,
                    "recording_key": digest(
                        [slot, turn, line, line_hash, entry["source"]]
                    ),
                    "seconds": int(entry["source"]["timestamp"] - stamp),
                    "output_minus_write": round(stamp - modified, 1),
                }
            )
        entry["recording_leads"] = leads
        if mismatch := conflicting_labels(entry.get("mentions", {}), leads):
            entry["recording_conflicts"] = mismatch


def conflicting_labels(message, leads):
    """Report disjoint explicit labels. Silence never implies agreement."""
    return [
        field
        for field in ("device", "controller")
        if message.get(field)
        and any(
            lead["serial_mentions"].get(field)
            and set(message[field]).isdisjoint(lead["serial_mentions"][field])
            for lead in leads
        )
    ]


LIMITS = "Owner-selected recording at review time. Serial mentions and proximity do not prove device, tested revision or cause."


def approved_recording(home, scope, row, key):
    """Check current files on preview and confirmation. Persist no path or raw media."""
    from .camera import inspect

    matches = [r for r in row.get("recording_leads", []) if r["recording_key"] == key]
    if len(matches) != 1 or row.get("opposite_statements"):
        raise ValueError("Select one current recording for a single user message")
    lead = matches[0]
    if conflicting_labels(row.get("mentions", {}), matches):
        raise ValueError("Conflicting serial mentions")
    root, binding = camera_watch._binding(home, scope)
    with session(home / "camera-history", binding) as reader:
        event = reader.memory[lead["turn"]][0]
    record = event["record"]
    if event["slot"] != digest([binding, lead["name"]]) or not record:
        raise ValueError("Recording changed")
    aliases = camera_watch._reviewed(home, scope)["aliases"]
    checked = inspect(
        root / lead["name"],
        aliases,
        expected=(record["sidecar_sha256"], record["frames_sha256"], record["frames"]),
    )
    if checked["serial_mentions"] != lead["serial_mentions"]:
        raise ValueError("Serial labels changed")
    return {
        "tool_line": lead["line"],
        "tool_sha256": lead["tool_sha256"],
        "limits": LIMITS,
        "tested_revision": None,
        **{
            field: checked[field]
            for field in (
                "frames",
                "frames_sha256",
                "sidecar_sha256",
                "span_ms",
                "reported_total_ms",
                "serial_mentions",
            )
        },
    }


def validate_recording(item, statement):
    import re

    from .paired_topics import _hex

    if (
        not isinstance(item, dict)
        or set(item)
        != {
            "tool_line",
            "tool_sha256",
            "limits",
            "tested_revision",
            "frames",
            "frames_sha256",
            "sidecar_sha256",
            "span_ms",
            "reported_total_ms",
            "serial_mentions",
        }
        or statement["agent"] not in ("codex", "claude")
        or type(item["tool_line"]) is not int
        or not 0 < item["tool_line"] < statement["line"]
        or item["limits"] != LIMITS
        or item["tested_revision"] is not None
        or not all(
            _hex(item[k]) for k in ("tool_sha256", "sidecar_sha256", "frames_sha256")
        )
        or type(item["frames"]) is not int
        or not 1 <= item["frames"] <= 4096
        or type(item["span_ms"]) is not int
        or not 0 <= item["span_ms"] < 2**53
        or (
            item["reported_total_ms"] is not None
            and (
                type(item["reported_total_ms"]) is not int
                or not 0 <= item["reported_total_ms"] < 10**8
            )
        )
    ):
        raise ValueError("Invalid recording")
    labels = item["serial_mentions"]
    if not isinstance(labels, dict) or set(labels) != {"device", "controller"}:
        raise ValueError
    for names in labels.values():
        if (
            not isinstance(names, list)
            or len(names) > 8
            or not all(
                isinstance(n, str) and re.fullmatch(r"[\w .+-]{1,64}", n) for n in names
            )
        ):
            raise ValueError


# A recording attachment carries no verified revision. Keep free-form
# comparisons available in explicit lookup, outside the prompt hook.
_EVIDENCE_WORDS = frozenset(
    [
        "again",
        "any",
        "better",
        "evidence",
        "experiment",
        "experiments",
        "feedback",
        "get",
        "got",
        "happen",
        "happened",
        "improve",
        "improved",
        "measure",
        "measured",
        "prior",
        "recall",
        "recording",
        "recordings",
        "regress",
        "regressed",
        "remind",
        "report",
        "reported",
        "result",
        "results",
        "see",
        "show",
        "test",
        "tested",
        "tests",
        "worse",
    ]
)


def applies(home, scope, topic, question, recording):
    """Constrain automatic recording delivery to the labels in the saved reference."""
    from .auto_recall import _phrase, words
    from .conversation_search import _STOP

    labels = recording["serial_mentions"]
    data = camera_watch._reviewed(home, scope)
    aliases = {}
    for field in ("device", "controller"):
        aliases[field] = dict(data["aliases"].get(field, {}))
        for name in labels[field]:
            aliases[field].setdefault(name, [])
        for row in data.get("findings", []):
            aliases[field].setdefault(row[field], [])
    tokens = words(question)
    parsed = _constraints({"aliases": aliases, "findings": []}, " ".join(tokens))
    if parsed is None:
        return False
    matched, revision, qualifiers = parsed
    if revision or qualifiers:
        return False
    allowed = set(words(topic)) | _STOP | _EVIDENCE_WORDS
    for field, names in matched.items():
        if len(names) != 1 or set(labels[field]) != names:
            return False
        for name in names:
            for spelling in (name, *aliases[field][name]):
                if _phrase(tokens, spelling):
                    allowed.update(words(spelling))
    return set(tokens) <= allowed


def _constraints(data, question):
    """Recognize configured names, reserving their spans before parsing IDs."""
    text = norm(question)
    covered = set()
    matched = {}
    for field in ("device", "controller", "topic"):
        options = data["aliases"].get(field, {})
        for label in {r[field] for r in data["findings"]} | options.keys():
            for spelling in [label, *options.get(label, [])]:
                phrase = norm(spelling)
                if not phrase:
                    continue
                for match in re.finditer(
                    r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text
                ):
                    matched.setdefault(field, set()).add(label)
                    covered.update(range(*match.span()))
    rest = "".join(" " if i in covered else c for i, c in enumerate(text))
    revisions = set()
    qualifiers = set()
    for word in rest.split():
        if re.fullmatch(r"v[0-9]+|0x[0-9a-f]+", word):
            qualifiers.add(word)
        elif re.fullmatch(r"[a-f0-9]{7,64}", word):
            revisions.add(word)
        elif (re.search("[a-z]", word) and re.search("[0-9]", word)) or re.fullmatch(
            r"[0-9]{5,}|[a-f0-9]{65,}", word
        ):
            # Unrecognized model, variant or malformed revision. Never broaden to the family.
            return None
    if len(revisions) > 1 or re.search(
        r"\b(?:sdk|commit|revision|sha) +(?:[0-9]{1,2}|[a-f0-9]{3,6})\b", rest
    ):
        return None
    return matched, next(iter(revisions), ""), qualifiers
