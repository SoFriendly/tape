"""Owner-only search for dialogue after paired terminal mentions of known labels."""

import re
from collections import deque


def _words(text):
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


class LabelIndex:
    """Only configured phrases can match. Never return arbitrary log tokens."""

    def __init__(self, labels, query):
        self.names = {}
        for name in sorted(labels):
            term = _words(name)
            if 2 <= len(term) <= 80 and len(name) <= 100:
                self.names.setdefault(term, name)
        self.terms = sorted(self.names, key=lambda t: (-len(t), t))
        self.requested = self._matches(query)
        if not 2 <= len(self.requested) <= 8:
            raise ValueError("Use two to eight known labels")

    def _matches(self, text):
        words = " " + _words(text) + " "
        # Avoid counting one phrase twice when a shorter name is nested in it.
        matches = set()
        for term in self.terms:
            phrase = " " + term + " "
            if phrase in words:
                matches.add(term)
                words = words.replace(phrase, " | ")
        return matches

    def scan_pair(self, command, output):
        if max(len(command), len(output)) > 262144:
            return (None,)
        terms = self._matches(command) | self._matches(output)
        matched = self.requested & terms
        if len(matched) < 2:
            return ()
        return ((tuple(sorted(self.names[t] for t in matched)), len(terms - matched)),)


class AfterLabels:
    def __init__(self, index):
        self.index = index
        self.recent = deque(maxlen=32)
        self.segment = None
        self.last = None

    def observe(self, row):
        src = row["source"]
        stamp = src["timestamp"]
        segment = (src["agent"], src["session"], row["state"].get("segment"))
        if segment != self.segment or (self.last is not None and stamp < self.last):
            self.recent.clear()
        self.segment = segment
        self.last = stamp
        while self.recent and stamp - self.recent[0][0] > 300:
            self.recent.popleft()
        if hits := row.get("artifact_hits"):
            if segment[-1] is None or len(hits) != 1 or hits[0] is None:
                self.recent.clear()
            else:
                labels, extra = hits[0]
                self.recent.append((stamp, src["turn"] + 1, labels, extra))

    def annotate(self, entry):
        if not entry:
            self.recent.clear()
            return
        if not self.recent:
            return
        stamp, line, matched, extra = max(
            self.recent, key=lambda h: (len(h[2]), -h[3], h[0], h[1])
        )
        entry["after_labels"] = {
            "line": line,
            "seconds": int(entry["source"]["timestamp"] - stamp),
            "matched": matched,
            "other_labels": extra,
            "requested": len(self.index.requested),
        }
