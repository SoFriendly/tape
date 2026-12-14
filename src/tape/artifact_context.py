"""Bounded local hints from known artifact names in paired tool output."""

import re
from collections import defaultdict

# Require a full relative path. A filename or a suffix of another path is insufficient.
_PATH = re.compile(r"""(?:^|[\s"'(\[,=])([\w.-]+(?:/[\w.-]+)+)(?=$|[\s"')\],:])""")
WINDOW = 300


class ArtifactIndex:
    def __init__(self, data):
        self.paths = defaultdict(set)
        self.cards = {}
        for card in data["findings"]:
            key = card["id"]
            for name in card["sources"]:
                ref = data["sources"][name]
                for field in ("file", "directory"):
                    path = ref.get(field)
                    if not isinstance(path, str) or not _PATH.fullmatch(path):
                        continue
                    if len(path) > 512 or {"..", "."}.intersection(path.split("/")):
                        continue
                    self.paths[path].add((key, name))
                    self.cards[key] = {
                        k: card[k]
                        for k in ("device", "controller", "sdk_commit", "sdk_link")
                    }

    def scan(self, output):
        """Return only allowlisted IDs, never the command, path or tool text."""
        if not self.paths or len(output) > 262144:
            return ()
        return tuple(
            sorted(
                {
                    pair
                    for m in _PATH.finditer(output)
                    for pair in self.paths.get(m[1], ())
                }
            )
        )


class RecentArtifacts:
    """One forward pass per log. Never carry evidence between workspace segments."""

    def __init__(self, index):
        self.index = index
        self.recent = {}
        self.segment = None
        self.last = None

    def observe(self, row):
        segment = row["state"]["segment"]
        source = row["source"]
        now = source["timestamp"]
        if self.segment != segment or (self.last is not None and now < self.last):
            self.recent.clear()
        self.segment = segment
        self.last = now
        self.recent = {k: v for k, v in self.recent.items() if now - v[0] <= WINDOW}
        for pair in row.get("artifact_hits", ()):
            self.recent[pair] = (now, source["turn"] + 1)

    def annotate(self, entry):
        if not entry:
            self.recent.clear()
            return
        if entry["speaker"] != "user" or not self.recent:
            return
        ids = {k for k, name in self.recent}
        if len(ids) != 1:
            return
        key = next(iter(ids))
        card = self.index.cards[key]
        labels = entry.get("mentions", {})
        if any(
            k in labels and labels[k] != [card[k]] for k in ("device", "controller")
        ) or any(
            not (card["sdk_commit"] or "").startswith(r)
            for r in labels.get("revision", [])
        ):
            self.recent.clear()
            return
        if not entry["label"]:
            return
        (key, name), (when, line) = max(self.recent.items(), key=lambda item: item[1])
        entry["artifact_context"] = {
            "id": key,
            **card,
            "source": name,
            "line": line,
            "seconds": int(entry["source"]["timestamp"] - when),
        }
