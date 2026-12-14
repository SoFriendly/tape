from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from tape import Tape
from tape.grid import _recover
from tape.vt_native import LiveEncoder


class PipelineTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "history"
        self.path.write_bytes(b"old")
        self.tape = Tape()
        for i in range(9):
            self.tape.record(np.full((64, 64), i % 4, dtype=np.uint8))

    def save(self):
        self.tape.save_indexed(self.path, codec="motion", interval=4, quality=100)

    def test_verified_once_when_exact(self):
        with patch("tape.grid._recover", wraps=_recover) as decode:
            self.save()
            self.assertEqual(decode.call_count, 3)
        with Tape.open(self.path) as reader:
            for i in range(9):
                np.testing.assert_array_equal(reader.recall(i), self.tape.recall(i))

    def test_background_failure(self):
        real = LiveEncoder.encode_grid
        calls = []

        def fail_second(encoder, source):
            calls.append(encoder)
            if len(calls) == 2:
                raise RuntimeError("worker failed")
            return real(encoder, source)

        with (
            patch.object(LiveEncoder, "encode_grid", fail_second),
            self.assertRaisesRegex(RuntimeError, "worker failed"),
        ):
            self.save()
        self.assertEqual(len(calls), 2)
        self.assertIsNone(calls[0].handle)
        self.assertEqual(self.path.read_bytes(), b"old")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_inconsistent_decode(self):
        def changed_once(*args):
            out = _recover(*args)
            if decode.call_count == 1:
                out[0, 0, 0] ^= 1
            return out

        with patch("tape.grid._recover", side_effect=changed_once) as decode:
            with self.assertRaisesRegex(ValueError, "Verification failed"):
                self.save()
            self.assertEqual(decode.call_count, 2)
        self.assertEqual(self.path.read_bytes(), b"old")
