import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from tape.bell_grid import BellGrid, observe, replay
from tape.grid_journal import GridJournal, GridSnapshot
from tape.journal import JournalReader
from tape.play import ACTIONS, START, play, session


class BellGridTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "bell.db"

    def ask(self, game, action, phrase):
        def choose(tools, query, *, force_single):
            self.assertNotIn("secret", query)
            return tools[0].name, {"action": action}, 7

        return replay(JournalReader(game, ACTIONS[:-1]), phrase, choose=choose)

    def test_reopen_and_visibility(self):
        text = 'secret 🔐 "this"\n\t' + "é" * 5000
        with BellGrid(self.path) as g:
            g.record(START, [])
            play(g, text, "unlock")
            play(g, "take key", "take key")
            play(g, "go well", "go well")
            play(g, "unlock", "unlock")
        with BellGrid(self.path) as g:
            play(g, "go vault", "go vault")
            play(g, "take bell", "take bell")
        with GridSnapshot(self.path) as snap:
            snap.grid.warm_points()
            first = self.ask(snap, "unlock", "first failed unlock")["record"]
            self.assertEqual(first["event"]["player"], text)
            self.assertEqual(first["state"], START)
            self.assertEqual(
                first["observation"],
                {"door": None, "visible_items": ["key"], "room": "inn"},
            )
            well = self.ask(snap, "go well", "first visit to well")["record"]
            self.assertEqual(
                well["observation"],
                {"door": "locked", "visible_items": ["coin"], "room": "well"},
            )
            self.assertEqual(well["state"]["inventory"]["key"], 1)
            opened = self.ask(snap, "unlock", "last successful unlock")["record"]
            self.assertEqual(opened["turn"], 4)
            self.assertEqual(opened["observation"]["door"], "open")
            self.assertNotIn("key", opened["state"]["inventory"])
            vault = self.ask(snap, "take bell", "first take bell")["record"]
            self.assertEqual(
                vault["observation"],
                {"door": "open", "visible_items": [], "room": "vault"},
            )
            self.assertEqual(vault["state"]["inventory"]["bell"], 1)
            self.assertEqual(self.ask(snap, "unlock", "unlock")["status"], "ambiguous")
            self.assertEqual(self.ask(snap, "ring", "first ring")["status"], "unknown")
            self.assertEqual(
                self.ask(snap, "ring", "first and last ring")["status"], "invalid"
            )

    def test_mismatch(self):
        for shift in (True, False):
            with (
                self.subTest(shift=shift),
                BellGrid(
                    self.path.with_suffix(f".{shift}"), codec="observed-zstd"
                ) as g,
            ):
                frame, origin = observe(0, START, [])
                if shift:
                    origin = np.asarray(origin) + 1
                else:
                    frame[10, 10] = 255
                g.append(
                    [
                        (
                            START,
                            [{"player": "look", "action": "look", "succeeded": True}],
                        )
                    ],
                    [frame],
                    [origin],
                )
                with self.assertRaisesRegex(ValueError, "camera disagrees"):
                    self.ask(g, "look", "first look")

    def test_session_preserves_input(self):
        command = "  take key  "
        with BellGrid(self.path, codec="observed-zstd") as game:
            game.record(START, [])
            with (
                patch(
                    "builtins.input",
                    side_effect=[command, "/replay first take key", "/quit"],
                ),
                patch("builtins.print") as output,
                patch(
                    "tape.fact_client.qwen_call",
                    return_value=("event_context", {"action": "take key"}, 10),
                ),
            ):
                session(game, JournalReader(game, ACTIONS[:-1]))
            self.assertEqual(len(game), 2)
            self.assertEqual(game.recall(1)[1][0]["player"], command)
            self.assertIn(command, output.call_args.args[0])

    def test_refuse_unrelated_grid(self):
        with GridJournal(self.path, (64, 64), codec="observed-motion"):
            pass
        with self.assertRaisesRegex(ValueError, "Bell Below"):
            BellGrid(self.path)
