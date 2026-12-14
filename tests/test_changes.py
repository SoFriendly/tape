import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.campaign import Campaign
from tape.deltas import DeltaWriter, changes
from tape.journal import Journal
from tape.spatial import SpatialBlock, SpatialHistory, write_history


class ChangeTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "history"
        self.game = Campaign()
        self.rows = [
            [{"x": True, "gone": None}, ["start"]],
            [{"x": 1, "gone": None}, []],
            [{"x": 1}, []],
            [{"x": 1}, [{"tag": ["a"]}, "end"]],
            [{"x": 0.0}, []],
            [{"x": -0.0}, []],
            [{"x": True, "gone": None}, []],
            [{"x": True, "gone": None}, []],
            [{}, []],
        ]
        for state, log in self.rows:
            self.game.record(state, log)
        self.expected = [
            (0, {"x": True, "gone": None}, [], ["start"]),
            (1, {"x": 1}, [], []),
            (2, {}, ["gone"], []),
            (3, {}, [], [{"tag": ["a"]}, "end"]),
            (4, {"x": 0.0}, [], []),
            (5, {"x": -0.0}, [], []),
            (6, {"x": True, "gone": None}, [], []),
            (8, {}, ["gone", "x"], []),
        ]

    def check_stream(self, history):
        self.assertEqual(
            json.dumps(list(changes(history)), sort_keys=True),
            json.dumps(self.expected, sort_keys=True),
        )
        self.assertEqual(
            list(changes(history, 0, 6, fields=["gone"], include_events=False)),
            [(2, {}, ["gone"], []), (6, {"gone": None}, [], [])],
        )
        self.assertEqual(list(changes(history, 0, 6, fields=[])), [self.expected[3]])
        self.assertEqual(list(changes(history, 2, 2)), [])
        self.assertEqual(list(changes(history, 3, 4)), [self.expected[4]])
        updates = list(changes(history, 1, 3))
        updates[-1][3][0]["tag"].clear()
        self.assertEqual(history.recall(3), self.rows[3])

    def test_sealed_and_pending(self):
        self.check_stream(self.game)
        with Journal(self.path, interval=4) as game:
            for state, log in self.rows:
                game.record(state, log)
            self.check_stream(game)
        with Journal(self.path) as game:
            self.check_stream(game)

    def test_indexed(self):
        for codec in ("hevc", "zstd", "xor"):
            for layout in ("page", "group"):
                with self.subTest(codec=codec, layout=layout):
                    write_history(
                        self.path, self.rows, interval=2, layout=layout, codec=codec
                    )
                    with SpatialHistory(self.path) as history:
                        with patch.object(
                            SpatialBlock, "recall", side_effect=AssertionError
                        ):
                            self.assertEqual(
                                list(changes(history, 4, 5)), [self.expected[5]]
                            )
                            self.assertEqual(history.blocks_read, 1)
                        self.check_stream(history)

    def test_export(self):
        with DeltaWriter() as writer:
            writer.write(
                self.path, changes(self.game), ticks=len(self.rows), interval=3
            )
        with SpatialHistory(self.path) as history:
            self.check_stream(history)

    def test_bounds(self):
        for start, end in [(-2, 0), (4, 3), (True, 2), (0, 9)]:
            with self.assertRaises(ValueError):
                list(changes(self.game, start, end))
        with self.assertRaises(TypeError):
            list(changes(self.game, fields="x"))
