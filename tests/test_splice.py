"""Bounded temporal decoding, fallback, and verified repairs."""

import random
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from tape import LiveTape
from tape.live import _SPLICE, _decode_packed, _decode_splice, _edges


class SpliceTests(TestCase):
    def test_edges(self):
        rng = random.Random(83)
        for _ in range(500):
            prefix, a, b, suffix = [rng.randbytes(rng.randrange(8)) for _ in range(4)]
            old, new = prefix + a + suffix, prefix + b + suffix
            n = min(len(old), len(new))
            left = right = 0
            while left < n and old[left] == new[left]:
                left += 1
            while right < n - left and old[-1 - right] == new[-1 - right]:
                right += 1
            self.assertEqual(_edges(old, new), (left, right))
        for old, new in [(b"", b"a"), (b"aaa", b"aaaa"), (b"abcd", b"abcd")]:
            self.assertEqual(_edges(old, new), (len(old), 0))

    def test_mixed_reopen(self):
        values = ["ü" * 2046 + letter for letter in "éèééê"]
        with TemporaryDirectory() as folder:
            path = Path(folder) / "stream"
            with LiveTape(path, codec="splice", max_delay=60) as tape:
                for v in [True, None]:
                    tape.put(v, agent="a")
                tape.flush()
                for v in values:
                    tape.put(v, agent="a")
                tape.flush()
                self.assertEqual(
                    [
                        tuple(r)
                        for r in tape.db.execute(
                            "SELECT codec,count FROM segments ORDER BY rowid"
                        )
                    ],
                    [("packed", 1), ("splice", 2)],
                )
            with LiveTape(path, codec="zstd") as tape:
                self.assertEqual(tape.recall(7)["value"], values[-1])
                self.assertEqual(
                    [r["value"] for r in tape.catch_up()["records"]],
                    [True, None, *values],
                )

    def test_segment_independence(self):
        with LiveTape(
            codec="splice", max_segments=1, batch_size=64, max_delay=60
        ) as tape:
            for i in range(128):
                tape.put("shared" * 40 + str(i), agent="a")
            tape.flush()
            self.assertEqual(
                tape.db.execute("SELECT count(*) FROM segments").fetchone()[0], 1
            )
            self.assertEqual(tape.recall(128)["value"], "shared" * 40 + "127")

    def test_propagated_damage(self):
        def damaged(*args):
            decoded = _decode_packed(*args)
            decoded[1] ^= 1
            return decoded

        with LiveTape(codec="splice", max_delay=60) as tape:
            with patch("tape.live._decode_packed", side_effect=damaged):
                values = ["abc" * 50 + str(i) for i in range(8)]
                for v in values:
                    tape.put(v, agent="a")
                tape.flush()
                self.assertEqual(
                    tape.db.execute(
                        "SELECT count(*) FROM memories WHERE length(fix)>0"
                    ).fetchone()[0],
                    8,
                )
                self.assertEqual(
                    [r["value"] for r in tape.catch_up()["records"]], values
                )
            with self.assertRaises(RuntimeError):
                tape.recall(8)

    def test_invalid_directory(self):
        with patch(
            "tape.live._decode_packed", return_value=np.zeros(4096, dtype=np.uint8)
        ):
            for data in [
                b"",
                b"\0",
                b"A",
                b"\1",
                b"\1" + _SPLICE.pack(1, 1, 0) + b"x",
                b"\1" + _SPLICE.pack(0, 4097, 0) + b"x",
                b"\2" + _SPLICE.pack(0, 3000, 0) * 2 + b"x",
            ]:
                with self.assertRaises(RuntimeError):
                    _decode_splice(data, 1)
