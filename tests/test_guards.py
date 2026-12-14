import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tape.bell_grid import replay
from tape.grid_journal import GridJournal, GridSnapshot
from tape.guards import SHAPE, GuardGrid, locate, positions
from tape.journal import JournalReader
from tape.play import ACTIONS, START, play, session


class GuardTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "guards.db"

    def test_new_page_default_keeps_existing_saves_readable(self):
        for requested, expected in [(None, 2048), (4096, 4096)]:
            path = self.path.with_name(str(expected))
            with GuardGrid(path, codec="zstd", page_size=requested) as g:
                g.record(START, [])
            with GuardGrid(path, codec="zstd") as g:
                self.assertEqual(
                    g.db.execute("PRAGMA page_size").fetchone()[0], expected
                )
                play(g, "look", "look")
            with GridSnapshot(path) as snap:
                self.assertEqual(snap.recall(1)[1][0]["player"], "look")
                self.assertEqual(positions(snap.grid, 0), positions(snap.grid, 1))

    def test_swaps_failure_absence_and_resume(self):
        for initial in (0, 1):
            path = self.path.with_name(str(initial))
            with (
                GuardGrid(path) as game,
                patch("tape.guards.randbelow", return_value=initial),
            ):
                game.record(START, [])
                self.assertEqual(game.visible(), [("Mira", "Orin")[initial]])
                for action in ("take key", "go well", "take coin", "take coin"):
                    play(game, action, action)
                self.assertEqual(positions(game.grid, 3), positions(game.grid, 4))
            with (
                GuardGrid(path) as game,
                patch("tape.guards.randbelow", side_effect=AssertionError),
            ):
                for action in (
                    "unlock",
                    "go vault",
                    "take bell",
                    "ring",
                    "drop coin",
                    "take coin",
                ):
                    play(game, action, action)
            with GridSnapshot(path) as snap:
                reader = JournalReader(snap, ACTIONS[:-1])
                self.assertEqual(
                    locate(reader, "Where was Mira on turn 3?")["record"]["room"],
                    ("well", "inn")[initial],
                )
                self.assertEqual(
                    locate(reader, "Where was Mira on turn 5?")["record"]["room"],
                    ("vault", "inn")[initial],
                )
                for t in (8, 9, 10):
                    self.assertIsNone(
                        locate(reader, f"Where was Mira on turn {t}?")["record"]["room"]
                    )
                self.assertEqual(
                    locate(reader, "Where is Orin?")["record"]["room"],
                    ("inn", "vault")[initial],
                )
                result = replay(reader, "my first take coin")
                self.assertEqual(
                    result["record"]["observation"]["visible_guards"],
                    [("Mira", "Orin")[initial]],
                )
        self.assertNotIn("track_ids", START)

    def test_failure_preserves_last_post(self):
        with GuardGrid(self.path, codec="zstd") as g:
            g.record(START, [])
            play(g, "go well", "go well")
            before = positions(g.grid, 1)
            g.db.execute(
                "CREATE TEMP TRIGGER fail BEFORE INSERT ON payload BEGIN SELECT RAISE(ABORT,'fail'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                play(g, "take coin", "take coin")
            self.assertEqual(len(g), 2)
            g.db.execute("DROP TRIGGER fail")
            play(g, "take coin", "take coin")
            self.assertEqual(positions(g.grid, 2)["Mira"], before["Orin"])

    def test_direct_and_ask_do_not_advance(self):
        with (
            GuardGrid(self.path, codec="zstd") as g,
            patch("tape.guards.randbelow", return_value=0),
        ):
            g.record(START, [])
            with (
                patch(
                    "builtins.input",
                    side_effect=[
                        "go well",
                        "take coin",
                        "Where is Mira?",
                        "/ask Where was Mira when I first took the coin?",
                        "Where was Orin on turn 0?",
                        "/quit",
                    ],
                ),
                patch("builtins.print") as output,
                patch(
                    "tape.fact_client.qwen_call",
                    return_value=("event_context", {"action": "take coin"}, 9),
                ) as classify,
            ):
                session(g, JournalReader(g, ACTIONS[:-1]))
            self.assertEqual(len(g), 3)
            classify.assert_called_once()
            output.assert_any_call("Turn 2 • Mira was at the well.")
            output.assert_any_call("Turn 0 • Orin was at the well.")

    def test_bounded_cache_and_isolation(self):
        with GuardGrid(self.path, codec="zstd") as g:
            g.record(START, [])
            for action in ("go well", "go inn", "go well", "take coin", "go inn"):
                play(g, action, action)
        with GridSnapshot(self.path) as snap:
            grid = snap.grid
            grid.cache_single_frames(2)
            frame = grid.recall(0)
            frame.fill(255)
            grid.recall(1)
            self.assertFalse((grid.recall(2) == 255).all())
            grid.recall(3)
            self.assertEqual(grid.decoded_frames, 2)
            grid.recall(4)
            grid.recall(5)
            grid.recall(0)
            self.assertEqual(grid.decoded_frames, 5)
            with self.assertRaises(ValueError):
                grid.cache_single_frames(-1)

    def test_reject_unrelated_archive(self):
        with GridJournal(self.path, SHAPE):
            pass
        with self.assertRaises(ValueError):
            GuardGrid(self.path)
