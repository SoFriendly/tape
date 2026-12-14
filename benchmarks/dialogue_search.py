"""Rank transcript passages using speaker labels and adjacent utterances."""

import json
from array import array
from bisect import bisect_left
from collections import Counter
from math import log
from re import findall

import zstandard as zstd

from tape.campaign import dump
from tape.video_quotes import QuoteIndex, _normalized


def expand_verbs(keywords):
    """Also probe possible base forms of English -ed and -ing words."""
    words = {_normalized(k) for k in keywords}
    for word in tuple(words):
        for suffix in ("ed", "ing"):
            if word.endswith(suffix) and len(word) >= len(suffix) + 4:
                stem = word[: -len(suffix)]
                words.update((stem, stem + "e"))
    return words


def _forms(word):
    # Keep both forms as exact word-filter probes. No stemming during capture.
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return (word, word[:-1])
    return (word, word + "s")


def passages(game, keywords, *, limit=4, radius=2):
    """Rank one-utterance-per-turn TAPE records. Return sorted evidence IDs.

    The caller supplies content words, including any speaker names. The
    transcript remains the only persistent search structure. Speaker labels
    help rank matches, but a name alone never selects an unrelated passage.
    """

    def candidates(variants):
        for t, pos, row, message in QuoteIndex().messages(
            game, variants, any_word=True
        ):
            yield t, row[1][pos].get("speaker"), message

    return rank_passages(
        len(game.rows), keywords, candidates, limit=limit, radius=radius
    )


def rank_passages(size, keywords, candidates, *, limit=4, radius=2):
    """The candidate function yields (turn, speaker, normalized text) for any probe."""
    keys, variants = _probes(keywords, limit, radius)
    if not variants:
        return []
    hits = {}
    counts = Counter()
    for t, speaker, message in candidates(variants):
        words = {variants[w] for w in findall(r"\w+", message) if w in variants}
        if not words:
            continue
        named = isinstance(speaker, str) and _normalized(speaker) in keys
        if t in hits:
            raise ValueError("Expected a single matching utterance per turn")
        hits[t] = (words, named, len(message))
        counts.update(words)
    return _select(size, hits, counts, limit, radius)


def _select(size, hits, counts, limit, radius):
    weights = {w: log((size + 1) / n) for w, n in counts.items()}

    def score(t):
        words, named, length = hits[t]
        values = {w: weights[w] for w in words}
        for distance in range(1, min(radius + 1, size)):
            for neighbor in (t - distance, t + distance):
                if neighbor in hits:
                    for word in hits[neighbor][0]:
                        values.setdefault(word, weights[word] / (distance + 1))
        value = sum(values[w] for w in sorted(values)) / (1 + length / 1200)
        return (-value * (1.5 if named else 1), t)

    selected = set()
    used = 0
    for t in sorted(hits, key=score):
        if t in selected:
            continue
        selected.update(range(max(0, t - radius), min(size, t + radius + 1)))
        used += 1
        if used == limit:
            break
    return sorted(selected)


def _probes(keywords, limit, radius):
    if type(limit) is not int or type(radius) is not int or limit < 1 or radius < 0:
        raise ValueError("Expected a positive limit and nonnegative radius")
    keys = {_normalized(k) for k in keywords if k.strip()}
    variants = {v: min(_forms(k), key=len) for k in sorted(keys) for v in _forms(k)}
    return keys, variants


class DialogueIndex:
    """Read-only search snapshot for one utterance per turn.

    Build once from a pinned reader. By default only the matching row numbers,
    speaker names and message lengths stay in memory. cache_rows also keeps a
    compressed copy of each verified row so the source can be closed.
    """

    _PAGE = 64

    def __init__(self, game, *, cache_rows=False):
        self._game = None if cache_rows else game
        self._size = len(game.rows)
        self._format = "H" if self._size <= 65536 else "I"
        self._lengths = array("I")
        self._speakers = []
        names = {}
        postings = {}
        self._pages = []
        if cache_rows:
            encoder = zstd.ZstdCompressor(level=1, write_checksum=True)
            self._decoder = zstd.ZstdDecompressor()
        for start in range(0, self._size, 512):
            rows = game.recall_many(range(start, min(start + 512, self._size)))
            for turn, (_, events) in enumerate(rows, start):
                messages = [
                    e
                    for e in events
                    if isinstance(e, dict) and isinstance(e.get("player"), str)
                ]
                if len(messages) > 1:
                    raise ValueError("Expected at most one utterance per turn")
                event = messages[0] if messages else {}
                text = _normalized(event.get("player", ""))
                speaker = event.get("speaker")
                name = _normalized(speaker) if isinstance(speaker, str) else None
                self._speakers.append(names.setdefault(name, name))
                self._lengths.append(len(text))
                for word in set(findall(r"\w+", text)):
                    if word not in postings:
                        postings[word] = array(self._format)
                    postings[word].append(turn)
            if cache_rows:
                for i in range(0, len(rows), self._PAGE):
                    raw = b"\n".join(dump(r).encode() for r in rows[i : i + self._PAGE])
                    # Some bindings reserve the uncompressed size in the
                    # returned bytes object. Copy only the used portion.
                    self._pages.append(memoryview(encoder.compress(raw)).tobytes())
        # Parallel offsets keep each exact word and its sorted row IDs in
        # contiguous buffers. No hashes can turn a collision into evidence.
        self._word_offsets = array("I", [0])
        self._row_offsets = array("I", [0])
        self._words = bytearray()
        self._turns = array(self._format)
        for key in sorted(postings):
            self._words.extend(key.encode())
            self._turns.extend(postings[key])
            self._word_offsets.append(len(self._words))
            self._row_offsets.append(len(self._turns))

    def _word(self, index):
        return self._words[self._word_offsets[index] : self._word_offsets[index + 1]]

    def _lookup(self, word):
        encoded = word.encode()
        count = len(self._word_offsets) - 1
        i = bisect_left(range(count), encoded, key=self._word)
        if i == count or self._word(i) != encoded:
            return ()
        return memoryview(self._turns)[self._row_offsets[i] : self._row_offsets[i + 1]]

    def passages(self, keywords, *, limit=4, radius=2):
        keys, variants = _probes(keywords, limit, radius)
        hits = {}
        counts = Counter()
        for word, root in variants.items():
            for t in self._lookup(word):
                if t not in hits:
                    hits[t] = (set(), self._speakers[t] in keys, self._lengths[t])
                words = hits[t][0]
                if root not in words:
                    words.add(root)
                    counts[root] += 1
        return _select(self._size, hits, counts, limit, radius)

    def search(self, keywords, *, limit=4, radius=2):
        """Return ordered turn-to-record evidence with isolated JSON values."""
        ids = self.passages(keywords, limit=limit, radius=radius)
        if self._game is not None:
            return dict(zip(ids, self._game.recall_many(ids), strict=True))
        result = {}
        page = None
        for t in ids:
            group, offset = divmod(t, self._PAGE)
            if page != group:
                rows = self._decoder.decompress(self._pages[group]).split(b"\n")
                page = group
            result[t] = json.loads(rows[offset])
        return result
