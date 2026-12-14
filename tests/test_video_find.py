from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.video_events import EventDirectory, VideoReader
from tape.video_memory import VideoBuffer, VideoJournal, VideoMemory


class FindTests(TestCase):
    def test_exact_values_reverse_rank_and_projection(self):
        with VideoBuffer() as game:
            game.record(
                {"player": {"hp": 8}},
                [{"npc": "Mira", "v": 0}, {"npc": "Orin", "v": False}],
            )
            game.record(
                {"player": {"hp": 6}},
                [
                    {"npc": "Mira", "v": False, "outcome": "lost"},
                    {
                        "npc": "Mira",
                        "v": None,
                        "outcome": "won",
                        "detail": {"note": "a and b"},
                    },
                ],
            )
            reader = VideoReader(game)
            self.assertEqual(reader.find_event({"npc": "Mira"}).status, "ambiguous")
            for which, expected in [
                ("first", (0, 0)),
                ("second", (1, 0)),
                ("last", (1, 1)),
            ]:
                hit = reader.find_event({"npc": "Mira"}, which)
                self.assertEqual((hit.turn, hit.event), expected)
            for value, expected in [(False, (1, 0)), (0, (0, 0)), (None, (1, 1))]:
                hit = reader.find_event({"npc": "Mira", "v": value})
                self.assertEqual((hit.turn, hit.event), expected)
            self.assertEqual(
                reader.find_event({"npc": "Orin", "v": 0}).status, "unknown"
            )
            self.assertEqual(reader.find_event({"detail.note": None}).status, "unknown")
            self.assertEqual(reader.find_event({"v": 0.0}).status, "unknown")
            with patch(
                "tape.video_events.qwen", return_value=('["state.player.hp"]', 22)
            ) as model:
                report = reader.ask(
                    'Show my hit points and outcome at the event where npc="Mira" and detail.note="a and b"?'
                )
                self.assertEqual(
                    report["answer"]["value"],
                    [{"turn": 1, "state.player.hp": 6, "event.outcome": "won"}],
                )
                self.assertEqual(report["answer"]["event"], 1)
                self.assertNotIn("Mira", model.call_args.args[0])
                self.assertNotIn("a and b", model.call_args.args[0])
                self.assertEqual(
                    reader.ask('How many events where npc="Mira"?')["answer"]["value"],
                    3,
                )
                for bad in [
                    'npc="Mira" or v=0',
                    "v=0 and v=0",
                    "v=NaN",
                    "v=[]",
                    "v=null trailing",
                    "detail..note=1",
                ]:
                    self.assertEqual(
                        reader.ask("Find the event where " + bad)["answer"]["status"],
                        "invalid",
                        bad,
                    )
                model.assert_called_once()

    def test_reopen_resume_and_legacy(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "a.hevc"
            with VideoJournal(path, indexed=True, word_index=True) as game:
                for t in range(130):
                    game.record(
                        {"t": t},
                        [{"npc": "Mira", "player": "hello"}]
                        if t == 65
                        else [{"action": "look"}],
                    )
            with VideoJournal(path, indexed=True) as game:
                self.assertIsNotNone(game.event_directory.word_filters)
                self.assertEqual(game.event_directory.extra_groups, 2)
                game.record({"t": 130}, [{"npc": "Orin"}])
            with VideoMemory(path) as game:
                reader = VideoReader(game)
                self.assertEqual(game.event_directory.extra_groups, 6)
                self.assertEqual(reader.find_event({"npc": "Mira"}).turn, 65)
                self.assertEqual(
                    reader.find_event({"action": "look"}, "count").value, 129
                )
                old = game.event_directory.encode(0)
                game.event_directory = EventDirectory.decode(old, len(game))
                self.assertIsNone(game.event_directory.extra_groups)
                self.assertEqual(reader.find_event({"npc": "Orin"}).turn, 130)
                self.assertIsNone(
                    game.event_directory.extended(
                        len(game), {}, [{"npc": "Mira"}]
                    ).extra_groups
                )

    def test_sparse_turns_and_dense_fallback(self):
        index = EventDirectory()
        for t in range(4096):
            index.add(t, {}, [{"v": 1}] * 2 if t in (0, 65) else [])
        data = index.encode()
        self.assertTrue(data.startswith(b"EX2"))
        restored = EventDirectory.decode(data, 4096)
        self.assertEqual(restored.extra_turns, (0, 65))
        self.assertEqual(restored.extra_groups, 3)
        for t in range(4096, 4160):
            restored.add(t, {}, [{"v": False}])
        self.assertIsNone(restored.extra_turns)
        self.assertTrue(restored.encode().startswith(b"EX1"))
        for bad in (b"EX2", b"EX2\0", b"EX2\2\1\0\1\0", b"EX1\x80", b"EX1\0"):
            with self.assertRaises(ValueError):
                EventDirectory.decode(bad + b"[[],{}]", 1)
