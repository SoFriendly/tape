"""Count attempts by turn, including sparse blocks, pending rows and legacy journals."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.campaign import Campaign
from tape.journal import Journal, JournalReader
from tape.recall import Reader

ACTIONS = ["look", "ring", "go inn"]


def event(ok=True, action="look"):
    return {"action": action, "succeeded": ok}


LOGS = [
    [],
    [event(), event(False), event(True, "ring")],
    [],
    [],
    [event(False)],
    [],
    [event()],
    [],
    [event(True, "ring")],
    [event()],
]


def fill(game):
    for i, events in enumerate(LOGS):
        game.record({"n": i}, events)


class CountTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "history"

    def check_ranges(self, reader):
        for lo in range(len(LOGS)):
            for hi in range(lo, len(LOGS)):
                for status in [None, True, False]:
                    expected = sum(
                        e["action"] == "look"
                        and (status is None or e["succeeded"] is status)
                        for events in LOGS[lo : hi + 1]
                        for e in events
                    )
                    result = reader.count(
                        "look", since=lo, through=hi, succeeded=status
                    )
                    self.assertEqual(
                        (result.status, result.turn, result.value), ("ok", hi, expected)
                    )
        self.assertEqual(reader.count("go inn").value, 0)
        self.assertEqual(reader.count("unknown").status, "invalid")
        for args in [{"since": False}, {"through": "7"}, {"succeeded": 1}]:
            self.assertEqual(reader.count("look", **args).status, "invalid")
        for args in [{"since": -1}, {"through": 10}, {"since": 7, "through": 4}]:
            self.assertEqual(reader.count("look", **args).status, "unknown")

    def test_memory_and_legacy(self):
        game = Campaign()
        fill(game)
        self.check_ranges(Reader(game, ACTIONS))
        with Journal(self.path) as game:
            game.db.executescript("DROP TABLE ranks; PRAGMA user_version=3;")
        with Journal(self.path, codec="zstd", interval=4) as game:
            fill(game)
            self.check_ranges(JournalReader(game, ACTIONS))

    def test_uneven_blocks(self):
        with Journal(self.path, interval=4) as game:
            for i, events in enumerate(LOGS):
                game.record({"n": i}, events)
                if i == 2:
                    game.flush()
            self.check_ranges(JournalReader(game, ACTIONS))
        with Journal(self.path) as game:
            reader = JournalReader(game, ACTIONS)
            self.assertEqual(reader.count("look").value, 5)
            self.assertEqual(reader.count("look", since=3, through=6).value, 2)
            self.assertEqual(game.blocks_read, 0)
            self.check_ranges(reader)
            game.record({"n": 10}, [{"action": "look"}])
            self.assertEqual(reader.count("look", succeeded=False).status, "unknown")
            self.assertEqual(reader.count("look").value, 6)

    def test_sparse_columns(self):
        with Journal(self.path, interval=64) as game:
            for i in range(128):
                game.record({"n": i}, [event(i % 2 == 1)] if i % 3 else [])
        with Journal(self.path) as game:
            reader = JournalReader(game, ACTIONS)
            answer = reader.count("look", since=5, through=121, succeeded=True)
            self.assertEqual(
                answer.value, len([i for i in range(5, 122) if i % 3 and i % 2])
            )
            self.assertEqual(game.blocks_read, 2)
            for n, i in enumerate((i for i in range(128) if i % 3 and i % 2), 1):
                self.assertEqual(reader.ordinal_match("look", n, True), (i, 0))

    @patch("tape.recall.qwen", return_value=("look", 21))
    def test_count_question(self, model):
        game = Campaign()
        fill(game)
        reader = Reader(game, ACTIONS)
        for suffix in [
            "before turn 2 and after turn 1",
            "from turn 3 to yesterday",
            "between turns 2 and 4 and 5",
            "while at the inn",
        ]:
            result = reader.ask("How often did I look " + suffix + "?")
            self.assertEqual(result["answer"]["status"], "invalid")
        model.assert_not_called()
        for suffix, n in [
            ("on turn 1", 2),
            ("between turns 1 and 4", 3),
            ("between turn 4 and turn 6", 2),
            ("before tick 4", 2),
            ("through turn 4", 3),
            ("since turn 4", 3),
            ("after turn 4", 2),
            ("from turn 1 to turn 4", 3),
        ]:
            self.assertEqual(
                reader.ask("How often did I look " + suffix + "?")["answer"]["value"], n
            )
        self.assertEqual(
            reader.ask("How many failed attempts did I make to look?")["answer"][
                "value"
            ],
            2,
        )
        self.assertEqual(
            reader.ask("How many times did I successfully look?")["answer"]["value"], 3
        )
        model.return_value = ("invented action", 17)
        self.assertEqual(
            reader.ask("How often did I eat?")["answer"]["status"], "unknown"
        )
