from unittest import TestCase

from benchmarks.github_standalone import SIZES, merge, separate
from tape.campaign import dump


class StandaloneTrial(TestCase):
    def test_exact_identifiers_and_newlines(self):
        a, b = "a" * 40, "0" * 40
        rows = [
            {"ref": a, "parents": [b], "body": "❄\r\n\n\r\n" + a},
            {"ref": b, "parents": [a], "body": r"\n\r\n" + "\x00"},
            {"ref": b, "body": "a" * 64 + "\n" + a.upper()},
        ]
        data = dump(rows).encode()
        prefix, payload = separate(data)
        self.assertEqual(len(prefix), SIZES.size + 40)
        self.assertEqual(merge(prefix, payload), data)
        with self.assertRaises(ValueError):
            merge(prefix[:-1], payload)

    def test_no_ids(self):
        for raw in [b"", b"[]", rb"\n\r\n", "緑".encode()]:
            self.assertEqual(merge(*separate(raw)), raw)
