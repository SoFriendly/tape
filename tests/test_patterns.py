from unittest import TestCase

import numpy as np

from tape.patterns import expand_changes, pack_changes


class PatternTests(TestCase):
    def test_roundtrip(self):
        rng = np.random.default_rng(18)
        for fields in (0, 1, 7, 8, 9, 65, 256):
            for turns in (1, 19, 1000):
                for rate in (0, 0.01, 0.5, 1):
                    data = rng.random((fields, turns)) < rate
                    flat, indices = pack_changes(data)
                    np.testing.assert_array_equal(
                        data, expand_changes(flat, indices, fields, turns)
                    )

    def test_repetition(self):
        dense = np.tile(np.eye(12, dtype=bool), (1, 1000))
        flat, indices = pack_changes(dense)
        self.assertEqual(len(indices), 12000)
        self.assertEqual(len(flat), 144)
