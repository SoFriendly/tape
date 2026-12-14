import sqlite3
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from tape.bell_grid import BellGrid, observe
from tape.grid_journal import GridSnapshot
from tape.play import START, play
from tape.recall import fields


class WriteCacheTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "game"

    def open(self):
        return BellGrid(self.path, codec="observed-zstd")

    def test_callback_and_input_isolation(self):
        def custom(turn, state, events):
            state["player"]["hp"] = 1
            events.clear()
            return observe(turn, state, events)

        with self.open() as game:
            game.observe = custom
            state = deepcopy(START)
            events = [{"action": "look", "player": "🔐", "data": {"flags": []}}]
            game.record(state, events)
            self.assertEqual(state, START)
            self.assertEqual(len(events), 1)
            expected = deepcopy([state, events])
            events[0]["data"]["flags"].append(5)
            state["world"]["inn"].clear()
            self.assertEqual(game.recall(0), expected)
            with GridSnapshot(self.path) as snap:
                self.assertEqual(snap.recall(0), expected)
        with self.open() as game:
            self.assertEqual(game.recall(0), expected)

    def test_pending_path_rollback(self):
        with self.open() as game:
            game.record(START, [])
            state = {**START, "quest": {"stage": 0, "empty": {}}}
            events = [{"action": "look", "extra": {"data": None}}]
            game.db.execute(
                "CREATE TEMP TRIGGER fail BEFORE INSERT ON grid_blocks BEGIN SELECT RAISE(ABORT,'failed'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                game.record(state, events)
            self.assertNotIn("state.quest.stage", game._known_paths)
            game.db.execute("DROP TRIGGER fail")
            game.record(state, events)
            expected = {k for k, _ in fields(state, "state")} | {
                k for k, _ in fields(events[0], "event")
            }
            self.assertEqual(
                {k for (k,) in game.db.execute("SELECT name FROM paths")}, expected
            )
            self.assertEqual(len(game), 2)

    def test_source_cache_invalidation(self):
        with self.open() as game:
            game.record(START, [])
            play(game, "look", "look")
            self.assertEqual(len(game.grid._source_cache), 1)
            play(game, "look", "look")
            self.assertEqual(
                game.db.execute("SELECT video FROM payload WHERE start=2").fetchone(),
                (0,),
            )
            other = sqlite3.connect(self.path)
            try:
                with other:
                    other.execute("DELETE FROM payload WHERE start=0")
            finally:
                other.close()
            with self.assertRaisesRegex(OSError, "Missing grid block"):
                game.record(START, [])
            self.assertEqual(len(game), 3)
            self.assertFalse(game.grid._source_cache)

    def test_cache_limit_and_origins(self):
        with self.open() as game:
            frame, _ = observe(0, START, [])
            for x in range(35):
                for _ in range(2):
                    game.append([(START, [])], [frame], [[[(x, 0)]]])
            self.assertEqual(len(game.grid._source_cache), 32)
            for x in range(35):
                self.assertEqual(
                    game.grid.observed_at(x + 32, 32, x * 2 + 1), (x * 2 + 1, 4)
                )
                self.assertIsNone(game.grid.observed_at(x - 1, 32, x * 2 + 1))
