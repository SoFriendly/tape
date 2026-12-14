import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.journal import Journal, JournalReader
from tape.play import ACTIONS, START, play


class JournalTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "bell.db"
        self.plan = {
            "terms": ["look"],
            "field": "event.player",
            "which": "second",
            "offset": 0,
        }

    def test_page_size_is_persistent(self):
        for invalid in [True, 256, 2048.0, 3000, 131072]:
            with self.assertRaisesRegex(ValueError, "page size"):
                Journal(self.path, page_size=invalid)
        self.assertFalse(self.path.exists())
        with Journal(self.path, page_size=2048, codec="zstd") as game:
            game.record(START, [])
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "different SQLite page size"):
            Journal(self.path, page_size=4096)
        self.assertEqual(self.path.read_bytes(), before)
        with Journal(self.path) as game:
            self.assertEqual(game.db.execute("PRAGMA page_size").fetchone()[0], 2048)
            self.assertEqual(game[0][0], START)
            play(game, "look", "look")
        with Journal(self.path, page_size=2048) as game:
            self.assertEqual(len(game), 2)
            self.assertEqual(game[1][1][0]["player"], "look")

    def test_reopen(self):
        with Journal(self.path, interval=3) as game:
            game.record(START, [])
            for i in range(10):
                play(game, f"request {i}", "look")
        with Journal(self.path) as game:
            reader = JournalReader(game, ACTIONS)
            self.assertEqual(
                reader.lookup(self.plan | {"which": "unique"}).status, "ambiguous"
            )
            self.assertEqual(game.blocks_read, 0)
            self.assertEqual(reader.lookup(self.plan).value, "request 1")
            self.assertEqual(game.blocks_read, 1)
            self.assertEqual(
                reader.lookup(self.plan | {"which": "last"}).value, "request 9"
            )
            self.assertEqual(game.blocks_read, 2)
            self.assertEqual(
                reader.lookup(
                    self.plan | {"terms": ["request 5"], "which": "unique"}
                ).turn,
                6,
            )
            play(game, "once more", "look")
            self.assertEqual(
                reader.lookup(self.plan | {"which": "last"}).value, "once more"
            )

    def test_pending_and_rollback(self):
        game = Journal(self.path, interval=2)
        game.record(START, [])
        with (
            patch.object(game.encoder, "encode", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            play(game, "look", "look")
        game.close()
        with Journal(self.path, interval=2) as game:
            self.assertEqual(len(game), 1)
            self.assertEqual(game.recall(0), [START, []])
            self.assertFalse(game.db.execute("SELECT * FROM actions").fetchall())
            play(game, "grab", "take key")
        with Journal(self.path) as game:
            self.assertEqual(game.recall(1)[0]["inventory"]["key"], 1)
            self.assertGreater(game.cache[1].video_bytes, 0)

    def test_process_exit_with_pending_turns(self):
        script = """
import os, sys
from tape.journal import Journal
from tape.play import START, play
game = Journal(sys.argv[1], interval=8)
game.record(START, [])
for i in range(12):
    play(game, str(i), 'buy potion')
os._exit(87)
"""
        result = subprocess.run(
            [sys.executable, "-c", script, str(self.path)], check=False
        )
        self.assertEqual(result.returncode, 87)
        with Journal(self.path) as game:
            self.assertEqual(len(game), 13)
            self.assertEqual(len(game.tail), 5)
            self.assertEqual(game.recall(1)[0]["player"]["gold"], 4)
            self.assertEqual(game.recall(12)[0]["player"]["gold"], 0)
            self.assertEqual(
                [game.recall(i)[1][0]["player"] for i in range(1, 13)],
                list(map(str, range(12))),
            )

    def test_stale(self):
        with Journal(self.path) as a, Journal(self.path) as b:
            a.record(START, [])
            with self.assertRaises(RuntimeError):
                b.record(START, [])

    def test_corrupt(self):
        with Journal(self.path) as game:
            game.record(START, [])
            game.flush()
            with game.db:
                game.db.execute("UPDATE blocks SET payload=x'01'")
            with self.assertRaises(ValueError):
                game.recall(0)

    @patch("tape.recall.qwen")
    def test_malformed_retry(self, model):
        model.side_effect = [
            ('{"field":"event.outcome","terms":[]}', 20),
            (
                '{"field":"event.outcome","terms":["look"],"which":"unique","offset":0}',
                30,
            ),
        ]
        with Journal(self.path) as game:
            game.record(START, [])
            play(game, "look", "look")
            answer = JournalReader(game, ACTIONS).ask("What happened when I looked?")
            self.assertEqual(answer["answer"]["turn"], 1)
            self.assertEqual(answer["tokens"], 50)

    @patch("tape.recall.qwen")
    def test_explicit_turn(self, model):
        with Journal(self.path, interval=2) as game:
            game.record(START, [])
            play(game, "secret text", "drink")
            game.record(START, [{"player": "a"}, {"player": "b"}])
            game.flush()
            reader = JournalReader(game, ACTIONS)
            for question in (
                "At turn 7?",
                "At turn -1?",
                "turn 1 vs turn 2",
                "before turn 1",
                "from turn 1 to 2",
                "turn 1.5",
                "turn 1-2",
                "turn 1 or 2",
                "turn 1,000",
            ):
                self.assertNotEqual(reader.ask(question)["answer"]["status"], "ok")
            model.assert_not_called()
            self.assertEqual(game.blocks_read, 0)
            model.return_value = ("event.player", 25)
            answer = reader.ask("What was typed on turn #1?")
            self.assertEqual(answer["answer"]["value"], "secret text")
            self.assertEqual(
                reader.ask("Text from turn 1?")["answer"]["value"], "secret text"
            )
            self.assertEqual(answer["answer"]["turn"], 1)
            self.assertNotIn("secret text", model.call_args.args[0])
            self.assertEqual(game.blocks_read, 1)
            self.assertEqual(
                reader.ask("Text at turn 0?")["answer"]["status"], "unknown"
            )
            self.assertEqual(
                reader.ask("Text at turn 2?")["answer"]["status"], "ambiguous"
            )
            model.return_value = ("state.player.hp", 16)
            self.assertEqual(reader.ask("Health at tick 0?")["answer"]["value"], 6)
            model.return_value = ("state.secret", 30)
            self.assertEqual(
                reader.ask("Secret at turn 1?")["answer"]["status"], "invalid"
            )

    def test_summary_preserves_positions_and_rollback(self):
        with Journal(self.path, interval=2) as game:
            game.record(
                START,
                [
                    {"action": "look", "player": "a"},
                    {"action": "drink", "player": "b"},
                    {"action": "look", "player": "c"},
                ],
            )
            reader = JournalReader(game, ACTIONS)
            self.assertEqual(reader.lookup(self.plan).event, 2)
            self.assertEqual(
                reader.lookup(self.plan | {"which": "unique"}).status, "ambiguous"
            )
            with (
                patch.object(game.encoder, "encode", side_effect=RuntimeError),
                self.assertRaises(RuntimeError),
            ):
                play(game, "uncommitted", "look")
            self.assertEqual(reader.lookup(self.plan | {"which": "last"}).value, "c")
            play(game, "third", "look")
            play(game, "fourth", "look")
        with Journal(self.path) as game:
            reader = JournalReader(game, ACTIONS)
            for which, value in (("first", "a"), ("second", "c"), ("last", "fourth")):
                self.assertEqual(
                    reader.lookup(self.plan | {"which": which}).value, value
                )
            self.assertEqual(
                game.db.execute("SELECT count(*) FROM actions").fetchone()[0], 2
            )
            self.assertEqual(game.recall(1)[1][0]["player"], "third")

    def test_legacy_actions_remain_writable(self):
        with Journal(self.path) as game:
            game.db.executescript("""
                DROP TABLE actions;
                CREATE TABLE actions(name TEXT, turn INTEGER, pos INTEGER, PRIMARY KEY(name,turn,pos)) WITHOUT ROWID;
                PRAGMA user_version=0;
            """)
        with Journal(self.path) as game:
            self.assertFalse(game.compact_index)
            game.record(START, [])
            play(game, "first", "look")
        with Journal(self.path) as game:
            play(game, "second", "look")
            play(game, "last", "look")
            reader = JournalReader(game, ACTIONS)
            for which in ("first", "second", "last"):
                self.assertEqual(
                    reader.lookup(self.plan | {"which": which}).value, which
                )
            self.assertEqual(
                game.db.execute("SELECT count(*) FROM actions").fetchone()[0], 3
            )
