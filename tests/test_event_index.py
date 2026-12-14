"""Check warmed event lookups against the persistent journal and the original events."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.journal import Journal, JournalReader


def look(label, status):
    return {"action": "look", "player": label, "succeeded": status}


class EventIndexTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "world"

    def test_incremental(self):
        with Journal(self.path, interval=3) as game:
            reader = JournalReader(game, ["look", "ring"])
            reader.warm_events()
            game.record({}, [])
            game.record({}, [look("a", True), look("b", False)])
            self.assertEqual(reader.count("look").value, 2)
            self.assertEqual(reader.ordinal_match("look", 1, False), (1, 1))
            game.record({}, [look("c", False)])
            game.record(
                {}, [None, {"action": "ring", "succeeded": True}, look("d", True)]
            )
            self.assertEqual(reader.ordinal_match("look", 2, True), (3, 2))
            self.assertEqual(
                reader.count("look", since=1, through=2, succeeded=False).value, 2
            )
            self.assertEqual(reader.count("look").value, 4)
            game.flush()
            self.assertEqual(reader.count("ring").value, 1)
            game.record({}, [{"action": "look"}])
            self.assertEqual(reader.count("look", succeeded=True).status, "unknown")
            self.assertIsNone(reader.ordinal_match("look", 1, False))
            reader.clear_events()
            self.assertEqual(reader.count("look").value, 5)
        with Journal(self.path) as game:
            reader = JournalReader(game, ["look"])
            reader.warm_events()
            self.assertEqual(reader.count("look").value, 5)
            self.assertEqual(reader.ordinal_match("look", 4, None), (3, 2))
            self.assertIsNone(reader.ordinal_match("look", 1, True))
            result = reader.lookup(
                {"which": 4, "terms": ["look"], "offset": 0, "field": "event.player"}
            )
            self.assertEqual(result.value, "d")

    def test_sparse_columns(self):
        with Journal(self.path, interval=32) as game:
            for t in range(260):
                game.record({"n": t}, [look(str(t), t % 2 == 0)] if t % 3 else [])
        with Journal(self.path) as game:
            reader = JournalReader(game, ["look"])
            index = reader.warm_events()
            self.assertGreater(index.size_bytes(), 0)
            with patch.object(game, "_change_block", side_effect=AssertionError):
                for status in [True, False, None]:
                    turns = [
                        i
                        for i in range(260)
                        if i % 3 and (status is None or (i % 2 == 0) == status)
                    ]
                    self.assertEqual(
                        reader.count("look", succeeded=status).value, len(turns)
                    )
                    for n, t in enumerate(turns, 1):
                        self.assertEqual(
                            reader.ordinal_match("look", n, status), (t, 0)
                        )
                    self.assertIsNone(
                        reader.ordinal_match("look", len(turns) + 1, status)
                    )

    def test_failure_discards_partial_build(self):
        with Journal(self.path, interval=1, codec="zstd") as game:
            for i in range(4):
                game.record({"t": i}, [look(str(i), True)])
            reader = JournalReader(game, ["look"])
            original = game._change_block

            def fail(turn):
                if turn == 2:
                    raise ValueError("failed block")
                return original(turn)

            with (
                patch.object(game, "_change_block", side_effect=fail),
                self.assertRaises(ValueError),
            ):
                reader.warm_events()
            reader.warm_events()
            self.assertEqual(reader.count("look").value, 4)
            self.assertEqual(reader.ordinal_match("look", 4, None), (3, 0))
