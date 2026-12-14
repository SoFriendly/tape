"""A shared payload retains independent turn identities and event counts."""

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.journal import Journal, JournalReader


def pair(game, value=1):
    game.record({"item": value}, [])
    game.record({"item": None}, [{"action": "look", "succeeded": True}])


class ReuseTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "game"

    def test_repeat_across_restart(self):
        with Journal(self.path, interval=2, share_blocks=True) as game:
            pair(game)
        with Journal(self.path, interval=2) as game:
            with patch.object(game.encoder, "encode", side_effect=AssertionError):
                pair(game)
                pair(game)
            self.assertEqual(
                game.db.execute("SELECT payload FROM blocks WHERE start>0").fetchall(),
                [(0,), (0,)],
            )
        with Journal(self.path) as game:
            reader = JournalReader(game, ["look"])
            self.assertEqual(reader.count("look").value, 3)
            self.assertEqual(reader.ordinal_match("look", 3, True), (5, 0))
            self.assertEqual(reader.ordinal_match("look", 2, True), (3, 0))
            self.assertEqual(game.blocks_read, 1)
            value = game.recall(2)
            value[0].clear()
            self.assertEqual(game.recall(4)[0], {"item": 1})

    def test_exact_identity(self):
        with Journal(self.path, interval=2, codec="zstd", share_blocks=True) as game:
            for v in (1, True, 1.0, 0.0, -0.0, 1):
                pair(game, v)
            self.assertEqual(
                game.db.execute("SELECT count(*) FROM block_sources").fetchone()[0], 5
            )
        with Journal(self.path, interval=2) as game:
            pair(game)
            self.assertEqual(
                game.db.execute("SELECT count(*) FROM block_sources").fetchone()[0], 6
            )
            self.assertIs(type(game.recall(2)[0]["item"]), bool)
            self.assertIs(type(game.recall(10)[0]["item"]), int)

    def test_reject_corrupt_reference(self):
        with Journal(self.path, interval=2, codec="zstd", share_blocks=True) as game:
            pair(game)
            pair(game, 2)
            pair(game)
            pair(game)
        with Journal(self.path, codec="zstd") as game:
            self.assertEqual(game.recall(4)[0]["item"], 1)
            with game.db:
                game.db.execute("UPDATE blocks SET payload=2 WHERE start=6")
            with self.assertRaises(ValueError):
                game.recall(6)
            with game.db:
                game.db.execute("UPDATE blocks SET payload=4 WHERE start=6")
            with self.assertRaises(ValueError):
                game.recall(6)
            with game.db:
                game.db.execute("UPDATE blocks SET payload=0 WHERE start=6")
                game.db.execute("UPDATE blocks SET payload=x'01' WHERE start=0")
            with self.assertRaises(ValueError):
                game.recall(6)

    def test_failed_seal(self):
        with Journal(self.path, interval=2, codec="zstd", share_blocks=True) as game:
            game.record({"a": 1}, [])
            game.db.execute(
                """CREATE TRIGGER abort BEFORE DELETE ON pending BEGIN SELECT RAISE(ABORT,'abort'); END"""
            )
            with self.assertRaises(sqlite3.IntegrityError):
                game.record({"a": 2}, [])
            self.assertEqual(
                game.db.execute("SELECT count(*) FROM block_sources").fetchone()[0], 0
            )
            game.db.execute("DROP TRIGGER abort")
            game.record({"a": 2}, [])
            self.assertEqual(game.recall(1)[0], {"a": 2})

    def test_legacy(self):
        with Journal(self.path) as game:
            self.assertFalse(game.share_blocks)
        with self.assertRaises(ValueError):
            Journal(self.path, share_blocks=True)
        with Journal(self.path, interval=2, codec="zstd") as game:
            pair(game)
            pair(game)
            self.assertFalse(game.share_blocks)
            self.assertEqual(
                game.db.execute(
                    "SELECT count(*) FROM blocks WHERE typeof(payload)='blob'"
                ).fetchone()[0],
                2,
            )
            self.assertEqual(game.recall(2), game.recall(0))
