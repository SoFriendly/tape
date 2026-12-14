import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.play import ACTIONS, START, play
from tape.video_events import EventDirectory, VideoReader
from tape.video_memory import VideoBuffer, VideoJournal, VideoMemory, receive


class AutoVideoTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "auto.hevc"

    def test_crash_before_normal_exit(self):
        code = """
import os,sys
from tape.play import START,play
from tape.video_memory import VideoJournal
game=VideoJournal(sys.argv[1],indexed=True)
game.record(START,[])
play(game,"  take coin  ","take coin")
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", code, self.path], check=True)
        with VideoJournal(self.path, indexed=True) as game:
            self.assertEqual(game[1][1][0]["player"], "  take coin  ")
            self.assertFalse(game[1][1][0]["succeeded"])
            for action in ["go well", "take coin", "drop coin", "take coin"]:
                play(game, action, action)
        with VideoMemory(self.path) as game:
            reader = VideoReader(game, ACTIONS)
            for question, expected in [
                ("When did I first pick up the coin?", 3),
                ("When did I first fail to take the coin?", 1),
                ("When did I last try to take the coin?", 5),
                ("When did I take the coin for the second time?", 5),
            ]:
                self.assertEqual(reader.ask(question)["answer"]["turn"], expected)
            self.assertEqual(reader.count("take coin", succeeded=True).value, 2)
            self.assertEqual(reader.count("take coin", through=2).value, 1)
            self.assertEqual(
                list(map(json.loads, receive(BytesIO(self.path.read_bytes())))),
                list(game),
            )

    def test_reopen_and_rollback(self):
        with VideoJournal(self.path, indexed=True) as game:
            game.record(START, [])
            play(game, "look", "look")
            with (
                patch.object(Path, "replace", side_effect=OSError),
                self.assertRaises(OSError),
            ):
                play(game, "look", "look")
            self.assertEqual(VideoReader(game, ACTIONS).count("look").value, 1)
        with VideoMemory(self.path) as game:
            self.assertEqual(VideoReader(game, ACTIONS).count("look").value, 1)

    def test_position_status_fallback_and_counts(self):
        with VideoJournal(self.path, indexed=True) as game:
            for t in range(130):
                events = [{"action": "look", "succeeded": True}] * 2
                if t == 65:
                    events.append({"action": "look"})
                game.record({"x": t}, events)
        with VideoMemory(self.path) as game:
            reader = VideoReader(game, ACTIONS)
            self.assertEqual(reader.count("look").value, 261)
            self.assertEqual(reader.count("look", succeeded=True).status, "unknown")
            self.assertEqual(reader.ordinal_match("look", 2, None), (0, 1))
            self.assertEqual(reader.ordinal_match("look", 261, None), (129, 1))
            self.assertEqual(reader.ordinal_match("look", 262, None), None)
            self.assertEqual(game.decoded_frames, 2)
            self.assertEqual(reader.ordinal_match("look", 7, None), (3, 0))

    def test_legacy_upgrade_and_oversized_directory(self):
        with VideoJournal(self.path) as game:
            game.record(START, [])
            play(game, "initial", "look")
        with VideoJournal(self.path, indexed=True) as game:
            play(game, "again", "look")
        with VideoMemory(self.path) as game:
            self.assertIsNotNone(game.event_directory)
            self.assertEqual(VideoReader(game, ACTIONS).count("look").value, 2)
        with VideoJournal(self.path, indexed=True) as game:
            for i in range(5):
                game.record({"x" * 950 + str(i): i}, [{"action": "look"}])
        with VideoMemory(self.path) as game:
            self.assertIsNotNone(game.event_directory)
            self.assertGreater(len(game.event_directory.encode()), 4032)
            self.assertEqual(VideoReader(game, ACTIONS).count("look").value, 7)
        # An index exceeding the wide length field still falls back to scans.
        with VideoJournal(self.path, indexed=True) as game:
            game.record({"x" * 66000: 1}, [{"action": "look"}])
        with VideoMemory(self.path) as game:
            self.assertIsNone(game.event_directory)
            self.assertEqual(VideoReader(game, ACTIONS).count("look").value, 8)

    def test_dialogue_exceeds_one_picture_then_resumes(self):
        from tape.campaign import dump
        from tape.video_memory import _decode_packet

        rng = Random(731)
        rows = [
            [
                {"turn": t},
                [
                    {
                        "player": "🧭\0" + rng.randbytes(96).hex(),
                        "action": "look",
                        "succeeded": True,
                    }
                ],
            ]
            for t in range(129)
        ]
        with VideoJournal(self.path, indexed=True) as writer:
            index = writer.event_directory
            for t, row in enumerate(rows[:128]):
                index = index.extended(t, *row)
            writer._record_chunk([dump(row).encode() for row in rows[:128]], index)
        with VideoMemory(self.path) as game:
            self.assertEqual(game.event_directory.entry("look", True)[0], 128)
            for block in (0, 1):
                _, _, _, page, pictures = _decode_packet(game._packet(block))
                self.assertGreater(pictures, 1)
                self.assertLess(pictures, 8)
                self.assertEqual(len(page), 64)
            self.assertEqual(
                game.recall_many([127, 0, 64]), [rows[i] for i in (127, 0, 64)]
            )
        with VideoJournal(self.path, indexed=True) as writer:
            writer.record(*rows[-1])
        with self.path.open("rb") as source:
            self.assertEqual(list(map(json.loads, receive(source))), rows)
        with VideoMemory(self.path) as game:
            self.assertEqual(game.event_directory.entry("look", True)[0], 129)

    def test_handoff_and_append(self):
        with VideoJournal(self.path, indexed=True) as game:
            game.record(START, [])
            play(game, "look", "look")
        for staged in (True, False):
            with VideoBuffer.from_bytes(self.path.read_bytes(), staged=staged) as peer:
                self.assertIsNotNone(peer.event_directory)
                play(peer, "look", "look")
                data = b"".join(peer.snapshot())
            with VideoBuffer.from_bytes(data) as check:
                self.assertIsNotNone(check.event_directory)
                self.assertEqual(VideoReader(check, ACTIONS).count("look").value, 2)

    @patch("tape.video_memory._CLONE_MIN", 1)
    def test_copy_fallback_and_reader_pinning(self):
        from tape.video_memory import save_video

        rows = [
            [{"turn": i}, [{"action": "look", "succeeded": True}]] for i in range(132)
        ]
        save_video(self.path, rows[:127], shared=True)
        with VideoJournal(self.path, indexed=True) as game:
            game.record(*rows[127])
            with (
                VideoMemory(self.path) as pinned,
                patch("tape.video_memory._clone_file", return_value=False) as clone,
                patch(
                    "tape.video_memory.VideoMemory.__init__", side_effect=AssertionError
                ),
            ):
                for row in rows[128:]:
                    game.record(*row)
                    self.assertEqual(game[0], rows[0])
                self.assertEqual(clone.call_count, 4)
                self.assertEqual(list(pinned), rows[:128])
                self.assertEqual(list(game), rows)
        with VideoMemory(self.path) as restored:
            self.assertEqual(list(restored), rows)
            self.assertEqual(VideoReader(restored, ACTIONS).count("look").value, 132)

    @patch("tape.video_memory._CLONE_MIN", 1)
    def test_clone_path_rollback_and_shrinking_tail(self):
        from tape.video_memory import save_video

        def clone(source, dest):
            source.seek(0)
            dest.write_bytes(source.read())
            return True

        rows = [[{"t": i}, []] for i in range(65)]
        save_video(self.path, rows, shared=True)
        with VideoJournal(self.path, indexed=True) as game:
            game.record({"t": 65}, [])
            before = self.path.read_bytes()
            with (
                patch("tape.video_memory._clone_file", side_effect=clone),
                patch.object(Path, "replace", side_effect=OSError),
                self.assertRaises(OSError),
            ):
                game.record({"t": 66}, [])
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(len(game), 66)
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])
            # Exercise a smaller tail after a directory no longer fits.
            with patch("tape.video_memory._clone_file", side_effect=clone):
                name = "".join(Random(1).choices("ghijklmnopqrstuvwxyz", k=1400))
                game.record({name: 1}, [])
                before = self.path.stat().st_size
                with patch.object(EventDirectory, "encode", return_value=bytes(65536)):
                    game.record({"d" * 900: 3}, [])
                self.assertLess(self.path.stat().st_size, before)
            expected = list(game)
        with VideoMemory(self.path) as restored:
            self.assertEqual(list(restored), expected)
            self.assertIsNone(restored.event_directory)

    def test_transition_preserves_missing_null_types_and_order(self):
        before = {"gone": None, "changed": False, "same": "unchanged"}
        after = {"new": None, "changed": 0, "same": "unchanged"}
        events = [
            {"action": "look", "succeeded": False},
            {"action": "look", "succeeded": True},
        ]
        with VideoJournal(self.path, indexed=True) as game:
            game.record(before, [])
            game.record(after, events)
        for indexed in (True, False):
            with VideoMemory(self.path) as game:
                if not indexed:
                    game.event_directory = None
                reader = VideoReader(game, ACTIONS)
                hit = reader.transition("look", "first")
                self.assertEqual((hit.turn, hit.event), (1, 1))
                self.assertEqual(
                    hit.value,
                    {
                        "before": {"gone": None, "changed": False},
                        "after": {"new": None, "changed": 0},
                        "events": events,
                    },
                )
                self.assertIs(hit.value["before"]["changed"], False)
                self.assertIs(type(hit.value["after"]["changed"]), int)
                self.assertEqual(reader.transition("look", "second", None).event, 1)
                self.assertEqual(reader.transition("look", "second").status, "unknown")
                self.assertEqual(reader.transition("look", "first", False).event, 0)
                self.assertEqual(reader.transition("look", "all").status, "invalid")

    def test_change_question_model_only_sees_command_description(self):
        with VideoJournal(self.path, indexed=True) as game:
            game.record(START, [])
            play(game, "failed attempt", "take coin")
            play(game, "travel", "go well")
            play(game, "secret command #4321", "take coin")
            play(game, "undo", "drop coin")
        with (
            VideoMemory(self.path) as game,
            patch("tape.video_events.qwen", return_value=("take coin", 100)) as model,
        ):
            reader = VideoReader(game, ACTIONS)
            hit = reader.ask("What changed when I first picked up the coin?")["answer"]
            self.assertEqual(hit["turn"], 3)
            self.assertEqual(
                hit["value"]["events"][0]["player"], "secret command #4321"
            )
            self.assertNotIn("secret", model.call_args.args[0])
            self.assertNotIn("inventory", model.call_args.args[0])
            failed = reader.ask("What changed when I first failed to take the coin?")[
                "answer"
            ]
            self.assertEqual(failed["turn"], 1)
            self.assertEqual(failed["value"]["before"], {})
            self.assertEqual(failed["value"]["after"], {})
            self.assertFalse(failed["value"]["events"][0]["succeeded"])
            self.assertEqual(
                reader.ask("What changed when I last tried to take the coin?")[
                    "answer"
                ]["turn"],
                3,
            )

    def test_transition_rejects_index_disagreement_and_unknown_status(self):
        with VideoJournal(self.path, indexed=True) as game:
            game.record(START, [])
            game.record(START, [{"action": "look"}])
            reader = VideoReader(game, ACTIONS)
            self.assertEqual(reader.transition("look", "first").status, "unknown")
            self.assertEqual(reader.transition("look", "first", None).turn, 1)
            game.event_directory.stats["+take coin"] = [1, (1, 0)]
            with self.assertRaisesRegex(ValueError, "disagrees"):
                reader.transition("take coin", "first")

    def test_event_fields_distinguish_attempt_failure_and_success(self):
        with VideoJournal(self.path, indexed=True) as game:
            game.record(START, [])
            play(game, "look for the coin", "take coin")
            play(game, "travel", "go well")
            play(game, "acquire it", "take coin")
            play(game, "put it back", "drop coin")
        with (
            VideoMemory(self.path) as game,
            patch("tape.video_events.qwen", return_value=("take coin", 100)) as model,
        ):
            reader = VideoReader(
                game,
                ACTIONS,
                inventory_items=("coin", "potion"),
                locations=START["world"],
            )
            for question, turn, expected in [
                ("Where was I when I first tried to pick up the coin?", 1, "inn"),
                (
                    "What did I type when I first failed to take the coin?",
                    1,
                    "look for the coin",
                ),
                ("What did I type when I first picked up the coin?", 3, "acquire it"),
                (
                    "What was my health the first time I successfully picked up the coin?",
                    3,
                    6,
                ),
                (
                    "What was in my inventory when I first picked up the coin?",
                    3,
                    {"coin": 1, "potion": 1},
                ),
                ("What items were at the well when I first picked up the coin?", 3, []),
            ]:
                result = reader.ask(question)
                self.assertEqual(
                    (result["answer"]["turn"], result["answer"]["value"]),
                    (turn, expected),
                )
                self.assertEqual(reader.lookup(result["plan"]).value, expected)
            self.assertTrue(model.called)
            self.assertTrue(
                all("acquire it" not in call.args[0] for call in model.call_args_list)
            )
            self.assertEqual(
                reader.ask(
                    "What changed when I picked up the coin for the first time?"
                )["answer"]["turn"],
                3,
            )

    def test_middle_events(self):
        with VideoJournal(self.path, indexed=True) as game:
            for turn in range(193):
                game.record(
                    {"hp": turn},
                    [{"action": "take coin", "succeeded": ok} for ok in (False, True)],
                )
        with VideoMemory(self.path) as game:
            reader = VideoReader(game, ACTIONS)
            start = game.decoded_frames
            self.assertEqual(reader.ordinal_match("take coin", 90, True), (89, 1))
            self.assertLessEqual(game.decoded_frames - start, 1)
            self.assertEqual(reader.ordinal_match("take coin", 180, None), (89, 1))
            self.assertEqual(reader.ordinal_match("take coin", 90, False), (89, 0))
            self.assertEqual(
                reader.count("take coin", since=15, through=150).value, 272
            )
            self.assertEqual(
                reader.count("take coin", since=64, through=192, succeeded=False).value,
                129,
            )
            self.assertEqual(
                reader.ask("When did I take the coin for the 90th time?")["answer"][
                    "turn"
                ],
                89,
            )
            self.assertEqual(
                reader.ask("When did I take the coin for the 11st time?")["answer"][
                    "status"
                ],
                "invalid",
            )
            self.assertEqual(
                reader.transition("take coin", 90).value["before"], {"hp": 88}
            )

    def test_rank_fallback(self):
        from tape.video_events import EventDirectory

        d = EventDirectory()
        event = {"action": "look", "succeeded": True}
        d.add(0, {}, [event] * 3)
        d = EventDirectory.decode(d.encode(), 1)
        d = d.extended(128, {}, [event])
        self.assertEqual(d.counts("look", True), bytes([3, 0, 1]))
        legacy = d.encode(0)
        self.assertIsNone(EventDirectory.decode(legacy, 129).counts("look", True))
        for suffix in (b"", b"\x04", b"\x04\x03\x11", b"\x04\x03\x02", b"\x07"):
            with self.assertRaises(ValueError):
                EventDirectory.decode(legacy + b"\0" + suffix, 129)
        overflow = d.extended(129, {}, [event] * 255)
        self.assertEqual(overflow.encode(), overflow.encode(0))
        self.assertEqual(d.counts("look", True), bytes([3, 0, 1]))

    def test_retired_close_follows_publication_and_drains(self):
        from threading import Event

        started, release = Event(), Event()
        with VideoJournal(self.path, indexed=True) as game:
            game.record(START, [])
            old = game.reader
            close = old.close

            def delayed_close():
                started.set()
                try:
                    if not release.wait(5):
                        raise TimeoutError("retirement blocked publication")
                finally:
                    close()

            old.close = delayed_close
            try:
                game.record({"turn": 1}, [])
                self.assertTrue(started.wait(5))
                self.assertFalse(old.file.closed)
                with VideoMemory(self.path) as current:
                    self.assertEqual(current[1], [{"turn": 1}, []])
            finally:
                release.set()
            game.record({"turn": 2}, [])
            self.assertTrue(old.file.closed)
        self.assertIsNone(game._pending_close)
        self.assertIsNone(game._closer)

    def test_retired_close_error_before_next_publication(self):
        for on_exit in (False, True):
            self.path.unlink(missing_ok=True)
            with (
                self.assertRaisesRegex(OSError, "old close"),
                VideoJournal(self.path, indexed=True) as game,
            ):
                game.record(START, [])
                close = game.reader.close

                def fail_close(close=close):
                    close()
                    raise OSError("old close")

                game.reader.close = fail_close
                game.record({"turn": 1}, [])
                if not on_exit:
                    game.record({"turn": 2}, [])
            self.assertTrue(game.reader.file.closed)
            self.assertIsNone(game._closer)
            with VideoMemory(self.path) as current:
                self.assertEqual(len(current), 2)
                self.assertEqual(current[1], [{"turn": 1}, []])

    def test_state_on_either_side_of_success(self):
        with VideoJournal(self.path, indexed=True) as game:
            game.record(START, [])
            for command in ("take coin", "drink", "go well", "take coin", "drop coin"):
                play(game, command, command)
        with (
            VideoMemory(self.path) as game,
            patch("tape.video_events.qwen", return_value=("take coin", 100)) as choose,
            patch(
                "tape.recall.qwen",
                side_effect=AssertionError("unexpected field inference"),
            ),
        ):
            reader = VideoReader(
                game,
                ACTIONS,
                inventory_items=("potion", "coin"),
                locations=START["world"],
            )
            for q, turn, anchor, value in [
                (
                    "What was in my inventory immediately before I first picked up the coin?",
                    3,
                    4,
                    {},
                ),
                (
                    "What was in my bag right after I picked up the coin for the first time?",
                    4,
                    4,
                    {"coin": 1},
                ),
                (
                    "What items were at the well right before I first picked up the coin?",
                    3,
                    4,
                    ["coin"],
                ),
                (
                    "What items were at the well just after I first picked up the coin?",
                    4,
                    4,
                    [],
                ),
                (
                    "What items were at the well one turn after I first picked up the coin?",
                    5,
                    4,
                    ["coin"],
                ),
                (
                    "How many coins did I have after the first time I picked up the coin?",
                    4,
                    4,
                    1,
                ),
                (
                    "How many coins did I have one turn before the first time I picked up the coin?",
                    3,
                    4,
                    0,
                ),
                ("Where was I before I first failed to take the coin?", 0, 1, "inn"),
                ("Where was I before I first tried to take the coin?", 0, 1, "inn"),
                (
                    "What was my health after the first time I unsuccessfully picked up the coin?",
                    1,
                    1,
                    6,
                ),
                (
                    "What was my health before the 2nd time I tried to pick up the coin?",
                    3,
                    4,
                    10,
                ),
            ]:
                with self.subTest(question=q):
                    a = reader.ask(q)["answer"]
                    self.assertEqual(
                        (a["status"], a["turn"], a["anchor"], a["value"]),
                        ("ok", turn, anchor, value),
                    )
            self.assertTrue(choose.called)
            for call in choose.call_args_list:
                self.assertEqual(
                    call.args[0].split("Player description ")[-1],
                    '"picked up the coin"',
                )
            for question, status in [
                ("What did I type right before I first picked up the coin?", "invalid"),
                (
                    "How many shields did I have after I first picked up the coin?",
                    "unknown",
                ),
                ("What was my health before I second picked up the coin?", "unknown"),
                (
                    "What was my health before the 2st time I picked up the coin?",
                    "invalid",
                ),
            ]:
                self.assertEqual(reader.ask(question)["answer"]["status"], status)
