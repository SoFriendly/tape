from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import Memory
from tape.attempts import Attempts, excerpt

TRACE = """tests/test_model.py:18: in test_model
    test_model.replace(value)
pkg/core.py:23: in replace
    helper(value)
pkg/core.py:45: in helper
    if value.ready:
E   AttributeError: 'str' object has no attribute 'ready'
1 failed in 0.13s
"""


class TestAttempts(TestCase):
    def test_quoted_lines(self):
        selected = excerpt(TRACE)
        self.assertIn("test_model.replace", selected)
        self.assertIn("if value.ready", selected)
        self.assertNotIn("helper(value)", selected)
        self.assertTrue(
            all(line in TRACE.splitlines() for line in selected.splitlines())
        )
        for text in (
            TRACE * 2,
            TRACE.replace("pkg/core.py:23", "another diagnostic\npkg/core.py:23"),
            TRACE.replace("str", "password"),
            "E   IndexError: x",
            "",
            TRACE + "x" * 128001,
        ):
            self.assertIsNone(excerpt(text))

    def test_private_history(self):
        base = "1" * 40
        data = b"patch\n"
        key = sha256(data).hexdigest()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "local.cart"
            with Memory(path) as memory:
                attempts = Attempts(memory)
                attempts.record(base, "unit", data, TRACE, passed=False)
                attempts.record(base, "integration", data, "OK", passed=True)
                attempts.record(base, "unit", b"other", "OK", passed=True)
                attempts.record("2" * 40, "unit", data, "OK", passed=True)
                attempts.record(base, "unit", data, "OK", passed=True)
            with Memory(path, read_only=True) as memory:
                attempts = Attempts(memory)
                with patch.object(memory, "page_read", side_effect=AssertionError):
                    self.assertTrue(
                        attempts.previous(base, "unit", key, include_excerpt=True)[
                            "passed"
                        ]
                    )
                    self.assertIsNone(attempts.previous(base, "unit", key, before=0))
                    self.assertNotIn(
                        "excerpt", attempts.previous(base, "unit", key, before=4)
                    )
                hit = attempts.previous(
                    base, "unit", key, before=4, include_excerpt=True
                )
                self.assertFalse(hit["passed"])
                self.assertEqual(hit["excerpt"], excerpt(TRACE))
                self.assertEqual(
                    hit["source"],
                    {"sha256": sha256(TRACE.encode()).hexdigest(), "turn": 0},
                )
                with self.assertRaises(ValueError):
                    attempts.previous(base, "unit", key[:10])
                with self.assertRaises(ValueError):
                    attempts.previous(base, "unit", key, before=-1)
