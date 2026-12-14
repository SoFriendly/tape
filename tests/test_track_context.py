import unittest
from unittest.mock import Mock

import numpy as np

from tape import tracks
from tape.grid_journal import GridJournal
from tape.journal import JournalReader
from tape.sightings import track_context


class TrackContextTests(unittest.TestCase):
    def setUp(self):
        self.game = GridJournal(":memory:", tracks.SHAPE, codec="steps")
        self.addCleanup(self.game.close)
        self.choose = Mock(return_value=("event_context", {"action": "look"}, 21))
        self.reader = JournalReader(self.game, ["look"])

    def append(self, ids, rows):
        t = len(self.game)
        event = {"action": "look", "player": f"look #{t}", "succeeded": True}
        self.game.append(
            [({"track_ids": ids, "hp": 9 - t}, [event])],
            [tracks.frame(rows)],
            np.zeros((1, 1, 1, 2), int),
        )

    def ask(self, q):
        return track_context(self.reader, q, choose=self.choose)

    def test_historical_registry_and_absence(self):
        self.append({"Mira": 0, "Orin": 1}, [[8, 7, 4], [9, 7, 4]])
        self.append({"Mira": 0, "Orin": 1, "Ira": 2}, [[0, 0, 0], [8, 7, 4], [9, 7, 4]])
        self.assertEqual(self.ask("Where was Ira on turn 0?")["status"], "unknown")
        self.assertEqual(self.game.grid.decoded_frames, 0)
        self.assertIsNone(
            self.ask("Where was Mira on turn 1?")["record"]["observation"]
        )
        self.choose.assert_not_called()
        result = self.ask("Where was mira when I first inspected the room?")
        self.assertEqual(result["record"]["name"], "Mira")
        self.assertEqual(result["record"]["observation"], {"x": 8, "y": 7, "class": 4})
        self.assertEqual(result["record"]["event"]["player"], "look #0")
        self.assertEqual(result["record"]["state"]["hp"], 9)
        self.assertEqual(result["tokens"], 21)
        self.assertNotIn("mira", self.choose.call_args.args[1].lower())

    def test_ambiguous_and_invalid(self):
        self.append({"Mira": 0, "mira": 1}, [[0, 1, 1], [2, 3, 1]])
        for q, status in [
            ("Where was Mira on turn 0?", "ambiguous"),
            ("Where was Mira on turn 1?", "missing"),
            ("Where was Mira on turn 0 and 1?", "invalid"),
            ("Where was Mira when I first and last looked?", "invalid"),
            ("Where was Mira and Orin on turn 0?", "invalid"),
        ]:
            self.assertEqual(self.ask(q), {"status": status, "tokens": 0})
        self.choose.assert_not_called()
        self.assertEqual(self.game.grid.decoded_frames, 0)

    def test_invalid_ids(self):
        for ids in ({"A": 0, "B": 0}, {"A": True}, {"A": -1}, {"A": 4096}):
            self.append(ids, [[0, 0, 1]])
            with self.assertRaises(ValueError):
                self.ask(f"Where was A on turn {len(self.game) - 1}?")
