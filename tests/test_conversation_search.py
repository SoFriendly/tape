from unittest import TestCase

from tape.conversation_search import search


class Search(TestCase):
    def test_ties_stemming_and_query_syntax(self):
        rows = [(i, "locks") for i in range(8)]
        for method in ("turn", "context"):
            self.assertEqual(
                search(rows, 'Was it "locked" OR (', method=method), [7, 6, 5, 4, 3]
            )
            self.assertEqual(search(rows, "missing", method=method), [])
            self.assertEqual(search([], "locked", method=method), [])
        with self.assertRaises(ValueError):
            search(rows, "x" * 1201)

    def test_pair_keeps_best_and_will_not_promote_a_tied_timestamp(self):
        rows = list(
            enumerate(
                ["garden picnic", "garden picnic today", "garden picnic later today"]
                + ["unrelated"] * 7
            )
        )
        for method, wanted in (("turn", [0, 1, 2]), ("pair", [0, 2, 1])):
            self.assertEqual(
                search(rows, "When was the garden picnic?", method=method), wanted
            )
        self.assertEqual(
            search(rows, "garden picnic", method="pair", timestamps=[7] * 10), [0, 1, 2]
        )
        self.assertEqual(search(rows, "garden picnic", method="pair", limit=1), [0])
