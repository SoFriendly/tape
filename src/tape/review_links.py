"""Local review enrichment. Direct mentions and hash-verified citations are distinct."""

import json
import re
from collections import defaultdict

from .artifact_context import ArtifactIndex
from .bench_evidence import load, norm


class ReviewLinks:
    def __init__(self, data, exclude_patterns=()):
        self._data = data
        self._exclude = exclude_patterns
        self.artifacts = ArtifactIndex(data)
        self.aliases = data["aliases"]
        self.citations = defaultdict(list)
        self.assistant_citations = defaultdict(list)
        self.revisions = set()
        for card in data["findings"]:
            if card["sdk_commit"]:
                self.revisions.add(card["sdk_commit"])
            for name in card["sources"]:
                ref = data["sources"][name]
                if (
                    ref.get("speaker") not in ("user", "assistant")
                    or not ref.get("session")
                    or type(ref.get("line")) is not int
                ):
                    continue
                key = (ref.get("agent"), ref["session"], ref["line"], ref.get("sha256"))
                links = (
                    self.citations
                    if ref["speaker"] == "user"
                    else self.assistant_citations
                )
                links[key].append(
                    {
                        k: card[k]
                        for k in (
                            "id",
                            "topic",
                            "device",
                            "controller",
                            "sdk_commit",
                            "sdk_link",
                            "observation",
                            "limits",
                        )
                    }
                    | {"citation": name}
                )

    def labels(self):
        return {
            row[k]
            for row in self._data["findings"]
            for k in ("device", "controller", "topic")
        }

    def related_findings(self, label):
        """Local Deck joins use a literal ID, field or configured alias."""
        if not label or any(
            re.search(p, " " + norm(label) + " ") for p in self._exclude
        ):
            return set()
        return {
            r["id"]
            for r in self._data["findings"]
            if label.casefold() == r["id"].casefold()
            or any(
                norm(label) == norm(name)
                for field in ("device", "controller", "topic")
                for name in [r[field], *self.aliases.get(field, {}).get(r[field], [])]
            )
        }

    def mentions(self, text):
        """Keep dimensions independent. A mention does not identify the tested build."""
        words = " " + norm(text) + " "
        result = {}
        for field, options in self.aliases.items():
            labels = sorted(
                label
                for label, alts in options.items()
                if any(" " + norm(a) + " " in words for a in [label, *alts] if norm(a))
            )
            if labels:
                result[field] = labels
        for prefix in re.findall(r"\b[0-9a-f]{7,64}\b", words):
            hashes = [sha for sha in self.revisions if sha.startswith(prefix)]
            if len(hashes) == 1:
                result.setdefault("revision", []).append(prefix)
        return result

    def enrich(self, entry, digest, *, assistant=False):
        src = entry["source"]
        key = (src["agent"], src["session"], src["turn"] + 1, digest)
        if entry["speaker"] != "user":
            if (
                assistant
                and entry["speaker"] == "assistant"
                and digest
                and key in self.assistant_citations
            ):
                entry["cited_by"] = self.assistant_citations[key]
            return
        if digest and key in self.citations:
            entry["cited_by"] = self.citations[key]
        mentions = self.mentions(entry["quote"])
        if mentions:
            entry["mentions"] = mentions


def for_project(home, target):
    cfg = home / "bench.json"
    if not cfg.is_file() or cfg.is_symlink():
        return None
    try:
        config = json.loads(cfg.read_bytes())
        if str(target) in config["workspaces"]:
            return ReviewLinks(load(home), config.get("exclude_patterns", ()))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    return None


def matches(entry, query):
    if "recording_leads" in entry and query.endswith(".json"):
        return any(query == r["name"].casefold() for r in entry["recording_leads"])
    if any(query in r["name"].casefold() for r in entry.get("recording_leads", [])):
        return True
    if query in entry["quote"].casefold():
        return True
    if any(
        query in label.casefold()
        for labels in entry.get("mentions", {}).values()
        for label in labels
    ):
        return True
    if (
        not entry.get("cited_by")
        and (activity := entry.get("artifact_context"))
        and query in (activity["id"].casefold(), activity["source"].casefold())
    ):
        return True
    for card in entry.get("cited_by", []):
        if len(query) >= 7 and (card["sdk_commit"] or "").startswith(query):
            return True
        if any(
            query in card[k].casefold() for k in ("id", "topic", "device", "controller")
        ):
            return True
    return False


def previous_citation(turns, i):
    """Show the preceding user's reference as context only, never as an attribution."""
    segment, current = turns[i]
    if current["speaker"] != "user" or not current["label"]:
        return None
    for j in range(i - 1, -1, -1):
        block, entry = turns[j]
        if block != segment or entry is None:
            return None
        if entry["speaker"] != "user":
            continue
        elapsed = current["source"]["timestamp"] - entry["source"]["timestamp"]
        cards = entry.get("cited_by", [])
        if not 0 <= elapsed <= 300 or len(cards) != 1:
            return None
        card = cards[0]
        tags = current.get("mentions", {})
        for key in ("device", "controller"):
            if key in tags and tags[key] != [card[key]]:
                return None
        if any(
            not (card["sdk_commit"] or "").startswith(prefix)
            for prefix in tags.get("revision", [])
        ):
            return None
        return {
            "id": card["id"],
            "citation": card["citation"],
            "line": entry["source"]["turn"] + 1,
        }
    return None
