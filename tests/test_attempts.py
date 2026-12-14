import unittest
from array import array
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tape.fact_client import select_attempts
from tape.play import START, play
from tape.visual_game import _CODES, visual_game


class AttemptTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "game.db"

    def test_inventory_before_each_attempt(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            for action in (
                "take key",
                "take key",
                "drop key",
                "drop key",
                "take key",
                "go well",
                "unlock",
                "unlock",
            ):
                play(game, action, action)
            query = game.reader.fact
            for action, held, absent in [
                ("take key", 1, 2),
                ("drop key", 1, 1),
                ("unlock", 1, 1),
            ]:
                self.assertEqual(
                    query(field="event.count", action=action, before_held="key")[
                        "value"
                    ],
                    held,
                )
                self.assertEqual(
                    query(field="event.count", action=action, before_absent="key")[
                        "value"
                    ],
                    absent,
                )
            args = {
                "action": "take key",
                "before_absent": "key",
                "field": "event.player",
            }
            self.assertEqual(query(**args)["status"], "ambiguous")
            self.assertEqual(query(**args, occurrence=2)["turn"], 5)
            self.assertEqual(query(**args, occurrence="last", through=4)["turn"], 1)
            self.assertEqual(query(**args, since=2, through=5)["turn"], 5)
            self.assertEqual(query(**args, succeeded=False)["status"], "unknown")
            self.assertEqual(query(**args, through=9)["status"], "unknown")
            self.assertEqual(
                query(
                    field="state.inventory.key",
                    action="unlock",
                    before_held="key",
                    offset=-1,
                )["value"],
                1,
            )
            self.assertEqual(
                query(field="state.inventory.key", action="unlock", before_held="key")[
                    "value"
                ],
                0,
            )

    def test_pinned_and_growing(self):
        args = {"field": "event.count", "action": "look", "before_held": "potion"}
        with visual_game(self.path) as game:
            game.record(START, [])
            play(game, "look", "look")
            with visual_game(self.path, read_only=True) as snapshot:
                self.assertEqual(snapshot.reader.fact(**args)["value"], 1)
                for action in ("buy potion", "look", "drink", "look"):
                    play(game, action, action)
                self.assertEqual(snapshot.reader.fact(**args)["value"], 1)
                snapshot.advance(3)
                self.assertEqual(snapshot.reader.fact(**args)["value"], 2)
                snapshot.advance()
                self.assertEqual(snapshot.reader.fact(**args)["value"], 3)
                self.assertEqual(
                    snapshot.reader.fact(**args, since=3, through=3)["value"], 1
                )

    def test_shared_prefix_detaches_after_new_attempts(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            for action in ("look", "look", "take key", "look", "drop key", "look"):
                play(game, action, action)
            count = {"field": "event.count", "action": "look"}
            query = game.reader.fact
            self.assertEqual(query(**count, before_absent="key", through=2)["value"], 2)
            self.assertEqual(query(**count, before_held="potion")["value"], 4)
            self.assertEqual(query(**count, before_held="key", through=4)["value"], 1)
            self.assertEqual(query(**count, before_absent="key")["value"], 3)
            self.assertEqual(query(**count, before_held="key", through=2)["value"], 0)
            self.assertEqual(query(**count, before_held="potion")["value"], 4)
            self.assertEqual(query(**count)["value"], 4)
            self.assertEqual(
                query(
                    field="event.action",
                    action="look",
                    before_absent="key",
                    occurrence=3,
                )["turn"],
                6,
            )

    def test_widen_mixed_turns_at_65536(self):
        # Exercise the reader cache with synthetic index pages, without rendering
        # sixty-five thousand pictures for a single integer boundary.
        with visual_game(self.path) as game:
            reader = game.reader
            field = "state.inventory.key"
            changes = reader._changes
            changes.next_turn = 65538
            changes.positions[field, "any"] = array("Q", [2, 65536])
            changes.counts[field] = bytearray([1, 2, 1])
            data = reader._outcomes.data
            data.extend(bytes(65536))
            for turn in (1, 3, 65535):
                data[turn] = _CODES["look"] + 1
            reader.indexed = len(data)

            def matches(held, hi):
                return list(reader._inventory_matches("look", None, "key", held, hi))

            self.assertEqual(matches(True, 65535), [3, 65535])
            changes.counts["state.inventory.coin"] = bytearray([2, 1])
            changes.positions["state.inventory.coin", "any"] = array("H", [65535])
            self.assertEqual(
                list(reader._inventory_matches("look", None, "coin", True, 65535)),
                [1, 3, 65535],
            )
            data.extend([_CODES["look"] + 1] * 2)
            reader.indexed = len(data)
            self.assertEqual(matches(True, 65536), [3, 65535, 65536])
            self.assertEqual(
                list(reader._inventory_matches("look", None, "coin", False, 65537)),
                [65536, 65537],
            )
            self.assertEqual(
                list(reader._inventory_matches("look", None, "coin", True, 65537)),
                [1, 3, 65535],
            )
            self.assertEqual(matches(False, 65537), [1, 65537])

    def test_legacy_unknowns_and_large_counts(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            for n in (300, 0, 300, 0):
                state = {**START, "inventory": {"potion": n}}
                game.record(
                    state, [{"action": "look", "succeeded": True, "outcome": "seen"}]
                )
            args = {"action": "look", "field": "event.count"}
            self.assertEqual(game.reader.fact(**args, before_held="potion")["value"], 3)
            self.assertEqual(
                game.reader.fact(**args, before_absent="potion")["value"], 1
            )
            self.assertEqual(
                game.reader.fact(
                    field="state.inventory.potion",
                    action="look",
                    before_held="potion",
                    occurrence=2,
                    offset=-1,
                )["value"],
                300,
            )

    def test_bad_filter(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            for args in (
                {"before_absent": "key"},
                {"action": "look", "before_held": "gold"},
                {"action": "look", "before_held": False},
                {"action": "look", "before_held": "coin", "before_absent": "key"},
            ):
                with self.assertRaises(ValueError):
                    game.reader.fact(field="event.count", **args)

    def test_selection(self):
        args = {
            "action": "unlock",
            "item": "key",
            "inventory": "absent",
            "outcome": "failed",
            "since": 7,
            "through": 15,
        }
        with patch(
            "tape.fact_client.qwen_call", return_value=("count_attempts", args, 101)
        ):
            self.assertEqual(
                select_attempts("Failed unlocks without key from 7 through 15?")[0],
                {
                    "field": "event.count",
                    "action": "unlock",
                    "before_absent": "key",
                    "succeeded": False,
                    "since": 7,
                    "through": 15,
                },
            )
            self.assertIsNone(
                select_attempts("Failed unlocks without key from 7 through 16?")[0]
            )
            args["action"] = "unsupported"
            self.assertIsNone(
                select_attempts("Failed unlocks without key from 7 through 15?")[0]
            )
