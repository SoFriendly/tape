from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from benchmarks.dialogue_search import expand_verbs, passages, rank_passages
from tape.video_background import BackgroundVideo
from tape.video_memory import VideoMemory


class DialogueSearchTests(TestCase):
    def test_named_speaker_breaks_tie_without_matching_unrelated_speech(self):
        rows = [
            (0, "Orin", "red tower"),
            (1, "Mira", "green door"),
            (2, "Mira", "red tower"),
        ]
        self.assertEqual(
            rank_passages(3, ["tower", "mira"], lambda _: rows, limit=1, radius=0), [2]
        )
        self.assertEqual(rank_passages(3, ["Mira"], lambda _: rows), [])

    def test_adjacent_words_and_plural_across_groups(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "dialogue.hevc"
            with BackgroundVideo(path, full_batches=True, word_index=True) as writer:
                for i in range(192):
                    line = {4: "river", 10: "lantern", 63: "river", 64: "lantern"}.get(
                        i, "silence"
                    )
                    writer.record({}, [{"player": line, "speaker": "Orin"}])
            with VideoMemory(path) as game:
                self.assertEqual(
                    passages(game, ["lanterns", "river"], limit=1, radius=1),
                    [62, 63, 64],
                )
                self.assertEqual(passages(game, ["lanterns"], limit=1, radius=0), [10])
                self.assertEqual(passages(game, ["ocean"]), [])

    def test_optional_verb_probes(self):
        terms = {"Marked", "closing", "red", "ring"}
        expanded = expand_verbs(terms)
        self.assertTrue({"marked", "mark", "closing", "close"} <= expanded)
        self.assertFalse({"r", "re"} & expanded)
        self.assertIn("Marked", terms)
        rows = [(0, None, "mark the map"), (1, None, "close the door")]
        self.assertEqual(rank_passages(2, terms, lambda _: rows, radius=0), [])
        self.assertEqual(rank_passages(2, expanded, lambda _: rows, radius=0), [0, 1])

    def test_bounds_and_empty(self):
        for limit, radius in [(0, 2), (1, -1), (1, True)]:
            with self.assertRaises(ValueError):
                rank_passages(1, [], None, limit=limit, radius=radius)
        self.assertEqual(rank_passages(0, [], None), [])
        self.assertEqual(
            rank_passages(2, ["rain"], lambda _: [(1, None, "rain")]), [0, 1]
        )


class DialogueIndexTests(TestCase):
    def test_snapshot_indexes_match_scans(self):
        from benchmarks.dialogue_search import DialogueIndex

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.hevc"
            with BackgroundVideo(path, full_batches=True, word_index=True) as writer:
                for t in range(517):
                    text = {
                        0: "Amber",
                        63: "Is the gate open?",
                        64: "Gates are closed",
                        511: "Café\nwater",
                        512: "cafe\u0301 doors",
                        516: "🧭 ζέβρα",
                    }.get(t, "other words")
                    writer.record(
                        {"t": t},
                        []
                        if t == 33
                        else [
                            {"speaker": "Mira" if t % 2 == 0 else "Bob", "player": text}
                        ],
                    )
            with VideoMemory(path) as game:
                index = DialogueIndex(game)
                cache = DialogueIndex(game, cache_rows=True)
                for query in [
                    ["mira", "gates", "gate"],
                    ["amber"],
                    ["Café", "door"],
                    ["ζέβρα"],
                    ["absent"],
                    ["other"],
                    [],
                ]:
                    ids = passages(game, query)
                    expected = {t: game.recall(t) for t in ids}
                    self.assertEqual(index.search(query), expected)
                    self.assertEqual(cache.search(query), expected)
            # Cached queries remain exact and isolated after closing the video.
            cached = cache.search(["water"])
            self.assertIn(511, cached)
            cached[511][0]["t"] = -1
            self.assertEqual(cache.search(["water"])[511][0]["t"], 511)

    def test_more_than_16_bit_turn_ids(self):
        from benchmarks.dialogue_search import DialogueIndex

        class History:
            rows = range(65537)

            def recall_many(self, turns):
                return [[{}, [{"player": "last"}] if t == 65536 else []] for t in turns]

        self.assertEqual(DialogueIndex(History()).passages(["last"], radius=0), [65536])

    def test_multiple_utterances_rejected(self):
        from unittest.mock import Mock

        from benchmarks.dialogue_search import DialogueIndex

        game = Mock(rows=range(1))
        game.recall_many.return_value = [[{}, [{"player": "one"}, {"player": "two"}]]]
        with self.assertRaisesRegex(ValueError, "one utterance"):
            DialogueIndex(game)
