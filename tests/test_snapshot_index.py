"""Verify complete snapshots after warming, restart, append and corruption."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.journal import Journal, JournalReader


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


class SnapshotTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "db"

    def test_sparse_typed_and_unicode(self):
        rows = [
            [{}, []],
            [{"é\n": None}, [{"actor": "A", "action": "look", "n": -0.0}]],
            [{"é\n": [False, 1]}, []],
            [{"é\n": [0, True]}, [{"actor": "☃", "action": "look", "n": 3}]],
            [{"flag": True}, [None, 1, {"x": "abc"}]],
            [{"flag": 1}, [{}]],
            [{"flag": 0.0}, [["a"]]],
            [{"flag": -0.0}, []],
            [{}, []],
        ]
        with Journal(self.path, interval=4) as game:
            for row in rows:
                game.record(*row)
        with Journal(self.path) as game:
            index = game.warm_snapshots()
            self.assertEqual(index.length, len(rows))
            self.assertGreater(index.size_bytes(), 0)
            game.recall(2)[0]["é\n"].clear()
            game.recall(4)[1][2]["x"] = "bad"
            with patch.object(game, "_change_block", side_effect=AssertionError):
                for i, row in reversed(list(enumerate(rows))):
                    self.assertEqual(canonical(game.recall(i)), canonical(row))
            for n in [-1, True, len(rows)]:
                with self.assertRaises(IndexError):
                    game.recall(n)
            game.clear_snapshots()
            self.assertEqual(game.recall(1), rows[1])

    def test_repeated_state_and_event_values_are_exact_and_independent(self):
        values = [10**120 + 1, -(2**63) - 1, -0.0, 5e-324, 1.7976931348623157e308]
        state = {"inventory": [{"key": values}], "a\x00b": "🔑"}
        with Journal(self.path, interval=4, codec="zstd") as game:
            for i in range(4):
                game.record(state, [{"input": str(i), "data": values}])
            game.warm_snapshots()
            old, events = game.recall(1)
            old["inventory"][0]["key"].clear()
            events[0]["data"].append(False)
            for i in range(4):
                expected = [state, [{"input": str(i), "data": values}]]
                self.assertEqual(canonical(game.recall(i)), canonical(expected))

    def test_append_and_combined(self):
        with Journal(self.path, interval=3, share_blocks=True) as game:
            for i in range(8):
                game.record({"t": i % 3}, [{"action": "look", "succeeded": True}])
        with Journal(self.path, interval=3) as game:
            reader = JournalReader(game, ["look"])
            reader.warm_history()
            self.assertEqual(game.blocks_read, 3)
            self.assertEqual(reader.count("look").value, 8)
            for i in range(8, 15):
                game.record({"t": i % 3}, [{"action": "look", "succeeded": True}])
                self.assertEqual(game.recall(i)[0]["t"], i % 3)
                self.assertEqual(reader.count("look").value, i + 1)
            game.flush()
            reader.warm_history()
            self.assertEqual(reader.ordinal_match("look", 15, None), (14, 0))
            self.assertEqual(game.warm_snapshots().length, 15)
            reader.clear_events()
            reader.warm_history()
            self.assertEqual(reader.count("look").value, 15)

    def test_long_variable_and_escaped_keys(self):
        rows = [
            [{"a": i}, [{'a"': None, "b\\": "😀" * 33000 + str(i), "c": 0}]]
            for i in range(2)
        ]
        with Journal(self.path, interval=2, codec="zstd") as game:
            for row in rows:
                game.record(*row)
            game.warm_snapshots()
            self.assertEqual(game.recall(1), rows[1])
            self.assertEqual(game.recall(0), rows[0])

    def test_corruption_clears_partial_indexes(self):
        with Journal(self.path, interval=1, codec="zstd") as game:
            for t in range(3):
                game.record({"t": t}, [{"action": "look"}])
            with game.db:
                game.db.execute("UPDATE blocks SET payload=x'01' WHERE start=1")
            reader = JournalReader(game, ["look"])
            with self.assertRaises(ValueError):
                reader.warm_history()
            self.assertIsNone(game._snapshots)
            self.assertIsNone(reader._events)
            with self.assertRaises(ValueError):
                game.recall(1)
