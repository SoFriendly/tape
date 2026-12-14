"""Local-only links from reviewed file locations to later conversation."""

import json
import os
import re
from collections import defaultdict
from pathlib import Path


class FolderIndex:
    """Match complete directory references. Never open paths from a session."""

    def __init__(self, home, project, links, query):
        self.paths = defaultdict(set)
        self.wanted = set()
        cfg = home / "bench-media.json"
        if not links or not cfg.is_file() or cfg.is_symlink():
            return
        root = Path(json.loads(cfg.read_bytes())["root"])
        if not root.is_absolute() or root.resolve() != root:
            return
        self.wanted = links.related_findings(query)
        if query in links.artifacts.cards:
            self.wanted = {query}
        for name, refs in links.artifacts.paths.items():
            folder = Path(name).parent
            if len(folder.parts) < 2:
                continue
            full = root / folder
            for label in (str(full), os.path.relpath(full, project)):
                if len(label) <= 512:
                    self.paths[label].update(key for key, _ in refs)
        if self.paths:
            names = "|".join(
                re.escape(p) for p in sorted(self.paths, key=len, reverse=True)
            )
            self.pattern = re.compile(
                r"(?<![\w./-])(" + names + r")(?=$|[\s/'\",;:)}\]\\])"
            )

    def scan_pair(self, command, output):
        if not self.paths:
            return ()
        if max(len(command), len(output)) > 262144:
            return (None,)
        names = {
            m[1] for text in (command, output) for m in self.pattern.finditer(text)
        }
        return tuple(sorted({key for name in names for key in self.paths[name]}))


class AfterFolder:
    """Keep only the last reported folder group and the next three user turns."""

    def __init__(self, index):
        self.index = index
        self.pending = None
        self.last = None
        self.segment = None

    def observe(self, row):
        src = row["source"]
        stamp = src["timestamp"]
        segment = (src["agent"], src["session"], row["state"]["segment"])
        if segment != self.segment or self.last is not None and stamp < self.last:
            self.pending = None
        self.segment = segment
        self.last = stamp
        if hits := row.get("artifact_hits"):
            self.pending = None
            if (
                segment[-1] is not None
                and len(hits) == 1
                and hits[0] in self.index.wanted
            ):
                self.pending = (hits[0], stamp, src["turn"] + 1)
                self.position = 0

    def annotate(self, entry):
        if not entry:
            self.pending = None
        if not self.pending:
            return
        key, stamp, line = self.pending
        seconds = entry["source"]["timestamp"] - stamp
        self.position += 1
        if self.position > 3 or seconds > 86400:
            self.pending = None
            return
        entry["after_folder"] = {
            "id": key,
            "line": line,
            "seconds": int(seconds),
            "position": self.position,
        }
