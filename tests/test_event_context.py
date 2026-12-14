import unittest
from unittest.mock import Mock

import numpy as np

from tape.grid_journal import GridJournal
from tape.journal import JournalReader
from tape.sightings import event_context


class EventContextTests(unittest.TestCase):
    def setUp(self):
        self.game = GridJournal(":memory:", (64, 64), codec="observed-zstd")
        self.addCleanup(self.game.close)
        rows = []
        for t, successes in enumerate(([False, True], [True], [False], [False])):
            log = [
                {
                    "action": "look",
                    "player": f"look #{t}/{i}",
                    "succeeded": ok,
                    "outcome": "seen" if ok else "dark",
                }
                for i, ok in enumerate(successes)
            ]
            rows.append(({"hp": 10 - t}, log))
        self.frames = np.full((4, 64, 64), 77, dtype=np.uint8)
        self.origins = np.zeros((4, 1, 1, 2), int)
        self.origins[2] = 100
        self.game.append(rows, self.frames, self.origins)
        self.reader = JournalReader(self.game, ["look"])
        self.choose = Mock(return_value=("event_context", {"action": "look"}, 21))

    def query(self, q):
        return event_context(
            self.reader, self.game.grid, q, 3, 9, choose=self.choose, include_event=True
        )

    def test_filtered_ranks_and_same_turn(self):
        for q, turn, pos in [
            ("What did I type on my first successful attempt to look?", 0, 1),
            ("Quote my first failed attempt to look.", 0, 0),
            ("Quote my latest successful try to look.", 1, 0),
            ("What did I type the second time I unsuccessfully looked?", 2, 0),
            ("Show my last attempt to look.", 3, 0),
            ("What did I type the third time I looked?", 1, 0),
        ]:
            with self.subTest(q=q):
                result = self.query(q)
                record = result["record"]
                self.assertEqual(record["event"], self.game.recall(turn)[1][pos])
                self.assertEqual(record["player_text"], f"look #{turn}/{pos}")
                self.assertEqual(record["state"], {"hp": 10 - turn})
                self.assertEqual(
                    record["observation"],
                    None if turn == 2 else {"turn": turn, "label": 77},
                )
                self.assertEqual(result["tokens"], 21)
                tool = self.choose.call_args.args[0][0]
                self.assertEqual(tool.inputSchema["required"], ["action"])
                self.assertNotIn("look #", self.choose.call_args.args[1])

    def test_unresolved_never_reads_map(self):
        for q, status in [
            ("Quote my attempt to look.", "ambiguous"),
            ("Quote my successful attempt to look.", "ambiguous"),
            ("Quote the 4th time I failed to look.", "unknown"),
        ]:
            result = self.query(q)
            self.assertEqual(result["status"], status)
            self.assertNotIn("record", result)
        self.assertEqual(self.game.grid.decoded_frames, 0)

    def test_reject_conflicts_and_extra_tool_arguments(self):
        for q in (
            "Quote my first and last attempt.",
            "Read my first try on turn #2.",
            "What did I type the 2rd time?",
            "Quote my twenty-first attempt.",
            "What was my last failed successful attempt?",
            "Read my last try before going home.",
            "Was my first attempt successful?",
            "What was my last attempt that didn't fail?",
        ):
            self.assertEqual(self.query(q)["status"], "invalid")
        self.choose.assert_not_called()
        for args in (
            {"action": "look", "occurrence": "last"},
            {"action": "look", "succeeded": True},
            {"action": "unknown"},
        ):
            self.choose.return_value = ("event_context", args, 31)
            self.assertEqual(
                self.query("Quote my attempt to look.")["status"], "invalid"
            )
        self.assertEqual(self.game.grid.decoded_frames, 0)

    def test_unknown_outcome(self):
        self.game.append(
            [({}, [{"action": "look", "player": "unchecked"}])],
            self.frames[:1],
            self.origins[:1],
        )
        for q in (
            "Quote my first failed attempt to look.",
            "Quote my last successful try to look.",
        ):
            self.assertEqual(self.query(q)["status"], "unknown")
        self.assertEqual(
            self.query("Quote my last attempt to look.")["record"]["player_text"],
            "unchecked",
        )

    def test_retry_unknown_action_keeps_rank_and_outcome(self):
        question = "Read back my last successful look."
        self.choose.side_effect = [
            ("event_context", {"action": "unknown"}, 13),
            ("event_context", {"action": "look"}, 18),
        ]
        result = self.query(question)
        self.assertEqual(result["tokens"], 31)
        self.assertEqual(result["record"]["turn"], 1)
        self.assertEqual(self.choose.call_args.args[1], question)
        self.choose.side_effect = None
        self.choose.return_value = ("event_context", {"action": "unknown"}, 5)
        self.assertEqual(self.query(question), {"status": "invalid", "tokens": 10})

    def test_changed_during_selection(self):
        def advance(*args, **kwargs):
            self.game.append([({}, [])], self.frames[:1], self.origins[:1])
            return "event_context", {"action": "look"}, 31

        self.choose.side_effect = advance
        with self.assertRaises(RuntimeError):
            self.query("Quote the last time I looked.")

    def test_ranked_literal_only_for_complete_commands(self):
        for question, t in [
            ("What were my exact words on my most recent look?", 3),
            ("Quote my first LOOK!", 0),
            ("Show me the third look.", 1),
            ("my latest look", 3),
        ]:
            with self.subTest(question=question):
                result = self.query(question)
                self.assertEqual(result["tokens"], 0)
                self.assertEqual(result["record"]["turn"], t)
        self.choose.assert_not_called()
        self.choose.return_value = ("event_context", {"action": "unknown"}, 2)
        for question in (
            "Quote my first look outside.",
            "Read my second look at the door.",
            "What did I drink on my last look?",
        ):
            with self.subTest(question=question):
                self.assertEqual(self.query(question)["status"], "invalid")
        self.assertTrue(self.choose.called)

    def test_literal_multiple_words_and_hidden_camera(self):
        self.game.append(
            [({}, [{"action": "go inn", "player": "I went home", "succeeded": True}])],
            self.frames[:1],
            self.origins[2:3],
        )
        self.reader = JournalReader(self.game, ["go inn", "look"])
        hit = self.query("Read back my last go inn.")
        self.assertEqual(hit["record"]["turn"], 4)
        self.assertIsNone(hit["record"]["observation"])
        self.choose.assert_not_called()
