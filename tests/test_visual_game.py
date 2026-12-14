import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from tape.deltas import changes
from tape.play import ACTIONS, START, play, propose
from tape.recall import Reader
from tape.visual_game import REFERENCE_BOX, VisualReader, visual_game


class VisualGameTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "visual.db"

    def test_wrong_database(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE other(id INTEGER PRIMARY KEY)")
        before = self.path.read_bytes()
        with self.assertRaises(ValueError), visual_game(self.path):
            self.fail("Opened unrelated file")
        self.assertEqual(before, self.path.read_bytes())

    def test_crash_recovery(self):
        subprocess.run(
            [
                sys.executable,
                "-c",
                """
import os
import sys
from tape.visual_game import VisualReader, visual_game
from tape.play import START, play
with visual_game(sys.argv[1]) as game:
    game.record(START,[])
    play(game, "look", "look")
    os._exit(0)
""",
                str(self.path),
            ],
            check=True,
            timeout=20,
        )
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(
                db.execute("SELECT count(rgb) FROM staging").fetchone()[0], 2
            )
        with visual_game(self.path) as game:
            self.assertEqual(len(game), 2)
            self.assertEqual(game.reader.count("look", succeeded=True).value, 1)
            self.assertEqual(game.recall(1)[1][0]["action"], "look")
            play(game, "take the key", "take key")
        with visual_game(self.path) as game:
            self.assertEqual(game.recall(2)[0]["inventory"], {"potion": 1, "key": 1})
            self.assertEqual(game.tape.pending, 0)
            self.assertEqual(game.tape.picture(2).size, (960, 576))
            self.assertEqual(
                game.tape.picture(2, box=REFERENCE_BOX, require_lossless=True).size,
                (352, 208),
            )

    def test_read_only_prefix(self):
        self.path = self.path.with_name("game #1?.db")
        with (
            self.assertRaises(sqlite3.OperationalError),
            visual_game(self.path, read_only=True),
        ):
            self.fail("Created a campaign")
        self.assertFalse(self.path.exists())
        with visual_game(self.path) as writer:
            writer.record(START, [])
            play(writer, "first pickup", "take key")
            with (
                patch("tape.live.LiveEncoder", side_effect=AssertionError),
                visual_game(self.path, read_only=True) as game,
            ):
                self.assertEqual(game.tape.pending, 2)
                self.assertEqual(len(game), 2)
                self.assertEqual(game.recall(1)[1][0]["player"], "first pickup")
                panel = game.tape.picture(2, box=REFERENCE_BOX, require_lossless=True)
                with self.assertRaises(PermissionError):
                    game.record(START, [])
                with self.assertRaises(PermissionError):
                    game.tape.put({}, agent="dm")
                with self.assertRaises(sqlite3.OperationalError):
                    game.tape.db.execute("DELETE FROM main.memories")
                play(writer, "another pickup", "take key")
                play(writer, "look", "look")
                writer.tape.flush()
                self.assertEqual(
                    game.tape.picture(
                        2, box=REFERENCE_BOX, require_lossless=True
                    ).tobytes(),
                    panel.tobytes(),
                )
                self.assertEqual(
                    game.reader.count("take key", succeeded=False).value, 0
                )
                self.assertEqual(game.reader.count("take key", succeeded=True).value, 1)
                self.assertEqual(game.tape.recall(concept="take key")["id"], 2)
                self.assertEqual(len(game.tape.find()), 2)
                self.assertEqual(len(game.tape.catch_up()["records"]), 2)
                self.assertFalse(game.tape.find("look"))
                self.assertNotIn("look", game.tape.concepts())
                for method in (game.tape.picture, game.tape.recall):
                    with self.assertRaises(KeyError):
                        method(3)
                self.assertFalse(game.tape.db.in_transaction)
            with visual_game(self.path, read_only=True) as later:
                self.assertEqual(len(later), 4)
                self.assertEqual(
                    later.reader.count("take key", succeeded=False).value, 1
                )

    def test_advance(self):
        with visual_game(self.path) as writer:
            writer.record(START, [])
            for a in ("take key", "take key", "drop key", "take key"):
                play(writer, a, a)
            with self.assertRaises(ValueError):
                writer.advance()
            with visual_game(self.path, read_only=True, through=1) as game:
                reader = game.reader
                self.assertEqual(len(game), 2)
                self.assertEqual(game.tape.pending, 2)
                self.assertEqual(reader.count("take key", succeeded=True).value, 1)
                self.assertEqual(reader.matches(["drop"], "first"), [])
                cursor = game.tape.catch_up()["cursor"]
                with patch.object(game.tape, "codes", wraps=game.tape.codes) as codes:
                    self.assertEqual(game.advance(3), 2)
                    self.assertEqual(reader.count("take key", succeeded=True).value, 1)
                    self.assertEqual(reader.count("take key", succeeded=False).value, 1)
                    codes.assert_called_once_with(2, 4)
                    self.assertEqual(reader.matches(["drop"], "first"), [(3, 0)])
                    self.assertEqual(game.tape.recall(concept="take key")["time_ms"], 2)
                    self.assertEqual(
                        [
                            r["time_ms"]
                            for r in game.tape.catch_up(cursor=cursor)["records"]
                        ],
                        [2, 3],
                    )
                    self.assertEqual(game.advance(), 1)
                    self.assertEqual(reader.count("take key", succeeded=True).value, 2)
                    self.assertEqual(reader.ordinal_match("take key", 2, True), (4, 0))
                    self.assertIs(game.reader, reader)
                for bad in [-1, False, 1.0, 2, 5, 2**63]:
                    with self.assertRaises((ValueError, IndexError)):
                        game.advance(bad)
                    self.assertEqual(len(game), 5)
                writer.tape.flush()
                self.assertEqual(game.advance(), 0)
                self.assertEqual(game.tape.pending, 0)
                play(writer, "new action", "look")
                self.assertEqual(game.advance(), 1)
                self.assertEqual(
                    game.tape.recall(6)["value"]["events"][0]["player"], "new action"
                )

    def test_advance_integrity(self):
        with visual_game(self.path) as writer:
            writer.record(START, [])
            play(writer, "a", "look")
            play(writer, "b", "look")
        with (
            visual_game(self.path, read_only=True, through=0) as game,
            closing(sqlite3.connect(self.path)) as db,
        ):
            with db:
                db.execute("UPDATE memories SET digest=zeroblob(32) WHERE id=3")
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                game.advance()
            self.assertEqual(len(game), 1)
            self.assertFalse(game.tape.find("look"))
            with db:
                db.execute("DELETE FROM memories WHERE id=2")
            with self.assertRaisesRegex(ValueError, "Missing visual turns"):
                game.advance()
            with db:
                db.execute("UPDATE stream_identity SET name='new'")
            with self.assertRaisesRegex(ValueError, "same campaign"):
                game.advance()
            self.assertEqual(len(game), 1)

    def test_read_only_cli(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            play(game, "look", "look")
        before = self.path.read_bytes()
        reply = subprocess.check_output(
            [
                sys.executable,
                "-m",
                "tape.play",
                "--visual",
                "--read-only",
                str(self.path),
            ],
            input="take key\n/ask What did I type on turn 1?\n/quit\n",
            text=True,
            timeout=20,
        )
        self.assertIn("Read-only campaign", reply)
        self.assertIn('Turn 1 • event.player = "look"', reply)
        self.assertEqual(self.path.read_bytes(), before)

    def test_outcome_pages(self):
        with patch("tape.visual_game._CODE_PAGE", 3):
            with visual_game(self.path) as game:
                game.record(START, [])
                play(game, "take", "take key")
                play(game, "take", "take key")
                play(game, "drop", "drop key")
                play(game, "take", "take key")
            with (
                visual_game(self.path) as game,
                patch.object(game.tape, "catch_up", side_effect=AssertionError),
            ):
                reader = game.reader
                self.assertEqual(reader.count("take key", succeeded=True).value, 2)
                self.assertEqual(
                    reader.count("take key", since=2, through=3, succeeded=False).value,
                    1,
                )
                self.assertEqual(reader.ordinal_match("take key", 2, True), (4, 0))
                play(game, "take", "take key")
                self.assertEqual(reader.count("take key", succeeded=False).value, 2)
                with game.tape.db:
                    game.tape.db.execute(
                        "UPDATE visual_codes SET labels=zeroblob(3) WHERE start=3"
                    )
                with self.assertRaisesRegex(ValueError, "outcome page"):
                    VisualReader(game).count("take key", succeeded=False)
            with closing(sqlite3.connect(self.path)) as db:
                db.execute("DROP TABLE visual_codes")
            with visual_game(self.path) as game:
                self.assertFalse(game.tape.status_pages)
                play(game, "drop", "drop key")
                self.assertEqual(
                    game.reader.count("take key", succeeded=False).value, 2
                )
                self.assertEqual(game.reader.count("drop key", succeeded=True).value, 2)

    def test_old_outcome_layout(self):
        from tape.visual_game import _digest

        with visual_game(self.path) as game:
            game.record(START, [])
            play(game, "take", "take key")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE visual_codes RENAME TO visual_status")
            labels = bytes([2, 1])
            db.execute(
                "UPDATE visual_status SET labels=?,digest=?",
                (labels, _digest(0, labels)),
            )
        with visual_game(self.path) as game:
            self.assertTrue(game.tape.status_pages)
            self.assertFalse(game.tape.coded)
            self.assertEqual(game.reader.count("take key", succeeded=True).value, 1)
            play(game, "retry", "take key")
            self.assertEqual(game.reader.count("take key", succeeded=False).value, 1)
        with visual_game(self.path) as game:
            self.assertEqual(
                game.tape.outcome_rows("take key", 0, 2), [(1, True), (2, False)]
            )

    def test_combined_codes(self):
        from tape.visual_game import _CODES

        self.assertEqual(set(_CODES), set(ACTIONS) | {"start"})
        with visual_game(self.path) as game:
            game.record(START, [])
            for a in ACTIONS:
                play(game, a, a)
            with patch.object(game.tape, "outcome_rows", side_effect=AssertionError):
                for i, a in enumerate(ACTIONS[:-1], 1):
                    self.assertEqual(game.reader.count(a).value, 1)
                    self.assertEqual(game.reader.ordinal_match(a, 1, None), (i, 0))
                    ok = game.recall(i)[1][0]["succeeded"]
                    self.assertEqual(game.reader.count(a, succeeded=ok).value, 1)
                    self.assertEqual(game.reader.count(a, succeeded=not ok).value, 0)
                play(game, "again", "look")
                self.assertEqual(game.reader.count("look", succeeded=True).value, 2)
                self.assertEqual(
                    game.reader.ordinal_match("look", 2, True), (len(game) - 1, 0)
                )

    def test_outcome_batch_rollback(self):
        with visual_game(self.path) as game:
            card = game.card(0, START, [])
            with self.assertRaisesRegex(ValueError, "visual turn"):
                game.tape.put_clip([card, card], agent="dm")
            self.assertEqual(
                game.tape.db.execute("SELECT count(*) FROM visual_codes").fetchone()[0],
                0,
            )
            game.record(START, [])
            play(game, "take", "take key")
            self.assertEqual(game.reader.count("take key", succeeded=True).value, 1)

    def test_indexed_visual_lookup(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            reader = VisualReader(game)
            for action in (
                "unlock",
                "take key",
                "go well",
                "unlock",
                "take coin",
                "drop coin",
                "unlock",
            ):
                play(game, action, action)
            plan = {
                "terms": ["unlock"],
                "which": 2,
                "offset": 0,
                "field": "event.outcome",
            }
            with patch.object(game.tape, "recall", wraps=game.tape.recall) as read:
                self.assertEqual(reader.count("unlock", since=1, through=5).value, 2)
                self.assertEqual(
                    reader.lookup(plan | {"which": "unique"}).status, "ambiguous"
                )
                read.assert_not_called()
                self.assertEqual(reader.lookup(plan).turn, 4)
                read.assert_called_once_with(5)
            success = plan | {"which": "last", "succeeded": True}
            self.assertEqual(reader.lookup(success).turn, 4)
            self.assertEqual(reader.count("unlock", succeeded=False).value, 2)
            game.tape.flush()
            play(game, "another unlock", "unlock")
            with patch.object(game.tape, "catch_up", wraps=game.tape.catch_up) as scan:
                self.assertEqual(reader.count("unlock", succeeded=False).value, 3)
                self.assertEqual(reader.lookup(success | {"succeeded": False}).turn, 8)
                self.assertEqual(reader.lookup(plan | {"which": "last"}).turn, 8)
                scan.assert_not_called()
            self.assertEqual(
                reader.lookup(plan | {"terms": ["dissolves"], "which": "first"}).turn, 4
            )
            self.assertEqual(
                reader.lookup(
                    plan | {"terms": ["drop", "coin"], "which": "unique"}
                ).turn,
                6,
            )
            self.assertEqual(
                reader.lookup(plan | {"which": 4, "succeeded": False}).status, "unknown"
            )

    def test_possession_counts_and_live_visibility(self):
        state = dict(START, inventory={"potion": 2}, player=dict(START["player"], hp=1))
        field = "state.inventory.potion"
        with visual_game(self.path) as writer:
            writer.record(state, [])
            for action in ("drink", "look", "drink", "buy potion", "drink"):
                play(writer, "I " + action, action)
            with visual_game(self.path, read_only=True, through=1) as view:

                def held(turn):
                    return view.reader.fact(field=field, span="possession", turn=turn)[
                        "span"
                    ]

                self.assertTrue(held(0)["ongoing"])
                self.assertEqual(held(1)["turns"], 2)
                self.assertEqual(
                    view.reader.fact(field=field, turn=1, span=True)["span"]["turns"], 1
                )
                view.advance(2)
                self.assertIsNone(held(1)["exited"])
                view.advance(3)
                result = held(2)
                self.assertTrue(result["held"])
                self.assertFalse(result["ongoing"])
                self.assertEqual(
                    (result["start"], result["end"], result["turns"]), (0, 2, 3)
                )
                self.assertIsNone(result["entered"])
                self.assertEqual(
                    result["exited"],
                    {"turn": 3, "before": 1, "value": 0, "events": writer.recall(3)[1]},
                )
                self.assertFalse(held(3)["held"])
                self.assertTrue(held(3)["ongoing"])
                view.advance()
                self.assertEqual(held(3)["exited"], held(4)["entered"])
                self.assertEqual(held(4)["exited"], held(5)["entered"])
                self.assertEqual(held(1), result)
                self.assertEqual(held(3)["turns"], 1)
                self.assertTrue(held(5)["ongoing"])
                self.assertEqual(
                    view.reader.fact(
                        field=field, change="increase", occurrence=1, span="possession"
                    )["span"],
                    held(4),
                )
                for path in ("state.player.gold", "state.inventory", "event.action"):
                    with self.assertRaises(ValueError):
                        view.reader.fact(field=path, span="possession")

    def test_possession_avoids_replay_and_mutable_cached_events(self):
        with visual_game(self.path) as writer:
            writer.record(START, [])
            for action in ("drink", "buy potion", "buy potion", "look"):
                play(writer, action, action)
            read = writer.reader.fact
            args = {"field": "state.inventory.potion", "span": "possession"}
            result = read(**args, turn=3)
            self.assertEqual(result["span"]["entered"]["turn"], 2)
            result["span"]["entered"]["events"].clear()
            with patch.object(
                writer.reader, "_evidence", wraps=writer.reader._evidence
            ) as evidence:
                again = read(**args, turn=2)
                evidence.assert_called_once_with(2, args["field"])
                self.assertEqual(
                    again["span"]["entered"]["events"][0]["action"], "buy potion"
                )

    def test_intervals_on_repeated_values(self):
        with visual_game(self.path) as writer:
            writer.record(START, [])
            for action in ("take key", "look", "drop key", "take key", "look"):
                play(writer, action, action)
            with visual_game(self.path, read_only=True, through=2) as view:
                read = view.reader.fact
                key = {"field": "state.inventory.key", "span": True}
                self.assertEqual(
                    read(**key, turn=0)["span"],
                    {"start": 0, "end": 0, "turns": 1, "ongoing": False},
                )
                self.assertEqual(
                    read(**key, turn=1)["span"],
                    {"start": 1, "end": 2, "turns": 2, "ongoing": True},
                )
                self.assertEqual(read(**key, turn=3), {"status": "unknown"})
                view.advance()
                first = {"start": 1, "end": 2, "turns": 2, "ongoing": False}
                self.assertEqual(read(**key, turn=2)["span"], first)
                self.assertEqual(
                    read(**key, change="increase", occurrence=1, through=1)["span"],
                    first,
                )
                self.assertEqual(
                    read(**key, action="drop key", offset=-1)["span"], first
                )
                self.assertEqual(
                    read(**key, change="increase"), {"status": "ambiguous"}
                )
                self.assertEqual(
                    read(**key)["span"],
                    {"start": 4, "end": 5, "turns": 2, "ongoing": True},
                )
                self.assertEqual(
                    read(field="state.oath", turn=3, span=True)["span"],
                    {"start": 0, "end": 5, "turns": 6, "ongoing": True},
                )
                self.assertNotIn("span", read(field="state.oath"))
                for invalid in (
                    {"field": "event.action", "span": True},
                    {"field": "event.count", "action": "look", "span": True},
                    {"field": "state.oath", "span": 1},
                ):
                    with self.assertRaises(ValueError):
                        read(**invalid)

    def test_adjacent_evidence(self):
        from tape.live import _unpack_zstd

        query = {"field": "state.inventory.key", "change": "any", "occurrence": "last"}
        with visual_game(self.path) as game:
            game.record(START, [])
            play(game, "take", "take key")
            game.tape.flush()
            with patch("tape.visual_game._unpack_zstd", wraps=_unpack_zstd) as decode:
                self.assertEqual(game.reader.fact(**query)["turn"], 1)
                decode.assert_called_once()
            play(game, "drop", "drop key")
            self.assertEqual(game.tape.pending, 1)
            pending = game.reader.fact(**query)
            self.assertEqual((pending["before"], pending["value"]), (1, 0))
            self.assertEqual(pending["events"][0]["player"], "drop")
            game.tape.flush()
            with patch("tape.live._unpack_zstd", wraps=_unpack_zstd) as decode:
                self.assertEqual(game.reader.fact(**query), pending)
                self.assertEqual(decode.call_count, 2)
        with visual_game(self.path, read_only=True, through=1) as view:
            with self.assertRaises(IndexError):
                view._transition(2)
            with self.assertRaises(IndexError):
                view._transition(0)
            self.assertEqual(view.reader.fact(**query)["events"][0]["player"], "take")

    def test_evidence_checks_both_digests(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            play(game, "take", "take key")
            game.tape.flush()
            db = game.tape.db
            for key in (1, 2):
                with self.subTest(key=key):
                    try:
                        db.execute(
                            "UPDATE memories SET digest=zeroblob(32) WHERE id=?", (key,)
                        )
                        with self.assertRaisesRegex(RuntimeError, "checksum"):
                            game.reader.fact(
                                field="state.inventory.key", change="increase"
                            )
                    finally:
                        db.rollback()

    def test_change_page_boundaries(self):
        # Keep a reader on the active page while a writer seals it and starts another.
        with patch("tape.change_pages.PAGE", 3), visual_game(self.path) as writer:
            writer.record(START, [])
            play(writer, "pick it up", "take key")
            with (
                visual_game(self.path, read_only=True) as live,
                patch.object(live.tape, "catch_up", side_effect=AssertionError),
            ):
                query = {"field": "state.inventory.key", "change": "any"}
                play(writer, "leave it here", "drop key")
                play(writer, "pick it back up", "take key")
                with patch.object(
                    live.tape, "_read_page", wraps=live.tape._read_page
                ) as read:
                    self.assertEqual(live.reader.fact(**query)["turn"], 1)
                    read.assert_called_once()
                    self.assertEqual(len(read.call_args.args[0][0]), 2)
                live.advance(2)
                self.assertEqual(
                    live.reader.fact(**query, occurrence="last")["turn"], 2
                )
                live.advance()
                self.assertEqual(live.reader.fact(**query, occurrence=3)["turn"], 3)
                self.assertEqual(live.reader.fact(**query, through=1)["turn"], 1)
                self.assertEqual(
                    live.reader.fact(**query, occurrence=4)["status"], "unknown"
                )
            self.assertEqual(
                [
                    row[0][:1]
                    for row in writer.tape.db.execute(
                        "SELECT data FROM visual_changes_v1 ORDER BY start"
                    )
                ],
                [b"Z", b"R"],
            )

    def test_change_page_rollback_and_restart(self):
        with visual_game(self.path) as writer:
            writer.record(START, [])
            writer.tape.flush()
            state = dict(START, inventory={"coin": 1})
            # Roll back a batch after a valid but uncommitted change.
            card = writer.card(1, state, [])
            with self.assertRaisesRegex(ValueError, "visual turn"):
                writer.tape.put_clip([card, card], agent="dm")
            play(writer, "look", "look")
            self.assertEqual(
                writer.reader.fact(field="state.inventory", change="any")["status"],
                "unknown",
            )
        with visual_game(self.path) as writer:
            play(writer, "take it", "take key")
            self.assertEqual(
                writer.reader.fact(field="state.inventory.key", change="increase")[
                    "turn"
                ],
                2,
            )
            self.assertEqual(
                writer.reader.fact(field="state.inventory.coin", change="any")[
                    "status"
                ],
                "unknown",
            )

    def test_change_page_integrity(self):
        with visual_game(self.path) as writer:
            writer.record(START, [])
            play(writer, "take it", "take key")
            with writer.tape.db:
                writer.tape.db.execute("UPDATE visual_changes_v1 SET digest=x'00'")
            with self.assertRaisesRegex(ValueError, "change page"):
                writer.reader.fact(field="state.inventory", change="any")
            with self.assertRaisesRegex(ValueError, "change page"):
                play(writer, "retry", "take key")
            self.assertEqual(len(writer), 2)
            with writer.tape.db:
                writer.tape.db.execute("DELETE FROM visual_changes_v1")
            with self.assertRaisesRegex(ValueError, "Missing change page"):
                writer.reader.fact(field="state.inventory", change="any")

    def test_legacy_change_history(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            for action in (
                "unlock",
                "take key",
                "take key",
                "go well",
                "unlock",
                "take coin",
                "drop coin",
            ):
                play(game, "typed " + action, action)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE visual_changes_v1")
        with visual_game(self.path, read_only=True, through=4) as view:
            reader = view.reader
            key = {"field": "state.inventory.key", "change": "any"}
            with patch.object(view.tape, "catch_up", wraps=view.tape.catch_up) as pages:
                result = reader.fact(**key)
                self.assertEqual(
                    (result["before"], result["value"], result["turn"]), (0, 1, 2)
                )
                self.assertEqual(reader.fact(**key, since=3)["status"], "unknown")
                self.assertEqual(reader.fact(**key, through=5)["status"], "unknown")
                self.assertEqual(pages.call_count, 1)
                view.advance()
                self.assertEqual(reader.fact(**key)["status"], "ambiguous")
                self.assertEqual(pages.call_count, 2)
                self.assertEqual(pages.call_args.kwargs["cursor"]["after"], 5)
                result = reader.fact(
                    field="state.inventory.key", change="decrease", since=5, through=5
                )
                self.assertEqual(
                    (result["before"], result["value"], result["id"]), (1, 0, 6)
                )
                self.assertEqual(result["events"], view.recall(5)[1])
                self.assertEqual(result["events"][0]["player"], "typed unlock")
                self.assertEqual(reader.fact(**key, occurrence=2), result)
                self.assertEqual(reader.fact(**key, occurrence=3)["status"], "unknown")
                self.assertEqual(reader.fact(**key, through=4)["turn"], 2)
                self.assertEqual(
                    reader.fact(
                        field="state.world.well", change="any", occurrence="last"
                    )["turn"],
                    7,
                )
                self.assertEqual(
                    reader.fact(
                        field="state.inventory", change="any", occurrence="last"
                    )["before"],
                    {"coin": 1, "potion": 1},
                )
                self.assertEqual(pages.call_count, 2)

    def test_change_filters(self):
        with visual_game(self.path) as game:
            game.record(START, [])
            play(game, "swear", "promise")
            fact = game.reader.fact
            self.assertIsNone(fact(field="state.oath", change="any")["before"])
            self.assertEqual(
                fact(field="state.oath", change="any", through=0)["status"], "unknown"
            )
            for invalid in (
                {"change": "new"},
                {"field": "event.action"},
                {"field": "state.oath", "change": "increase"},
                {"turn": 1},
                {"offset": 1},
                {"action": "look"},
                {"succeeded": False},
                {"occurrence": True},
            ):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    fact(**({"field": "state.inventory", "change": "any"} | invalid))

    def test_question_constraints(self):
        with visual_game(self.path) as game, patch("tape.recall.qwen") as model:
            game.record(START, [])
            play(game, "look", "look")
            play(game, "go well", "go well")
            play(game, "look", "look")
            reader = VisualReader(game)
            hit = reader.ask("Which objects were at the well at turn 2?")
            self.assertEqual(hit["answer"]["value"], ["coin"])
            self.assertEqual(
                reader.ask("What items were lying in the castle on turn 1?")["answer"][
                    "status"
                ],
                "unknown",
            )
            model.assert_not_called()
            model.return_value = (
                '{"field":"event.outcome","terms":["look"],"which":"unique","offset":0}',
                12,
            )
            self.assertEqual(
                reader.ask("How did my most recent attempt to look turn out?")[
                    "answer"
                ]["turn"],
                3,
            )
            self.assertEqual(
                reader.ask("What happened when I looked?")["answer"]["status"],
                "ambiguous",
            )
            model.return_value = ("event.action", 12)
            with patch.object(game.tape, "recall", wraps=game.tape.recall) as read:
                self.assertEqual(
                    reader.ask("What command did I enter on turn 2?")["answer"][
                        "value"
                    ],
                    "go well",
                )
                read.assert_called_once_with(3)

    def test_reference_outcomes(self):
        with (
            visual_game(self.path) as game,
            patch("tape.visual_game.secrets.randbelow", side_effect=range(5)),
            patch("tape.stream.inspect_frame") as vision,
            patch("tape.stream.qwen", return_value=("take key", 1)) as route,
        ):
            game.record(START, [])
            play(game, "grab", "take key")
            play(game, "again", "take key")

            def ask(selector):
                return game.reference("the " + selector, ACTIONS)

            for selector in [
                "first time I failed to successfully take the key",
                "first unsuccessful attempt to take the key after my second try",
                "first time I didn't take the key",
            ]:
                self.assertEqual(ask(selector)["status"], "invalid")
            route.assert_not_called()
            self.assertEqual(
                ask("second failed attempt to take the key")["status"], "missing"
            )
            vision.assert_not_called()
            vision.return_value = ("0002", 1)
            self.assertEqual(
                ask("last time I failed to take the key")["reference"], "0002"
            )
            game.tape.flush()
            play(game, "again", "take key")
            vision.return_value = ("0003", 1)
            self.assertEqual(
                ask("last unsuccessful try to take the key")["reference"], "0003"
            )
            self.assertEqual(ask("2nd failed attempt to take the key")["turn"], 3)
            vision.return_value = ("0001", 1)
            self.assertEqual(
                ask("first time I successfully took the key")["reference"], "0001"
            )
            vision.reset_mock()
            game.record(START, [{"action": "take key", "outcome": "unknown"}])
            self.assertEqual(
                ask("first failed attempt to take the key")["status"], "unknown"
            )
            vision.assert_not_called()

    def test_verified_reference(self):
        with (
            patch("tape.visual_game.secrets.randbelow", side_effect=[8172, 1, 10]),
            visual_game(self.path) as game,
        ):
            game.record(START, [])
            play(game, "look", "look")
            play(game, "again", "look")
        with (
            visual_game(self.path) as game,
            patch("tape.stream.inspect_frame") as vision,
            patch("tape.stream.qwen", return_value=("look", 1)),
        ):
            self.assertEqual(game.reference("3", ACTIONS)["status"], "missing")
            self.assertEqual(
                game.reference("the third time I looked", ACTIONS)["status"], "missing"
            )
            vision.assert_not_called()
            vision.return_value = ("0001", 1)
            self.assertEqual(game.reference("1", ACTIONS)["reference"], "0001")
            bad = game.reference("the second time I looked", ACTIONS)
            self.assertEqual(bad, {"action": "look", "turn": 2, "status": "unverified"})
            vision.return_value = ("0010", 1)
            self.assertEqual(
                game.reference("the second time I looked", ACTIONS)["reference"], "0010"
            )
            self.assertEqual(len(game), 3)
            path = self.path.with_suffix(".png")
            game.save_card(2, path)
            with Image.open(path) as image:
                self.assertEqual(image.size, (960, 576))
            with self.assertRaises(FileExistsError):
                game.save_card(1, path)
            reader = Reader(game, ACTIONS)
            proposed = propose("Repeat the action I took on turn 1", START, reader)
            self.assertEqual(proposed["action"], "look")
            self.assertEqual([r[0] for r in changes(game)], [0, 1, 2])
