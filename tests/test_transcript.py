from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.play import START, main
from tape.transcript import Transcript, messages, proposal
from tape.video_background import BackgroundVideo
from tape.video_memory import VideoMemory


class TranscriptTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "game.hevc"
        self.chat = Path(str(self.path) + ".chat.hevc")

    def run_game(self, mode, lines, *options):
        with (
            patch("sys.argv", ["play", mode, *options, "--transcript", str(self.path)]),
            patch("builtins.input", side_effect=lines),
            patch("builtins.print"),
            patch("tape.play.qwen", return_value=("take key", 13)),
        ):
            main()

    def test_centered_autosave_before_next_command(self):
        def commands():
            yield "take coin"
            # Inspect the on-disk file while the original game is still running.
            with VideoMemory(self.path) as game:
                self.assertEqual(len(game), 2)
                self.assertFalse(game[1][1][0]["succeeded"])
            yield "go well"
            yield "take coin"
            with VideoMemory(self.path) as game:
                self.assertEqual(len(game), 4)
                self.assertTrue(game[3][1][0]["succeeded"])
                self.assertEqual(game[3][0]["inventory"]["coin"], 1)
            yield "/quit"

        self.run_game("--video-auto", commands(), "--centered")
        with VideoMemory(self.chat) as log:
            self.assertEqual(
                [m["text"] for m in messages(log) if m["role"] == "player"],
                ["take coin", "go well", "take coin", "/quit"],
            )

    def test_reject_and_resume(self):
        self.run_game(
            "--video-auto", ["  Please take the key!  ", "n", "/state 0", "/quit"]
        )
        self.run_game("--video-background", ["take key", "/quit"])
        with VideoMemory(self.path) as game, VideoMemory(self.chat) as log:
            self.assertEqual(len(game), 2)
            self.assertEqual(game[0], [START, []])
            rows = list(messages(log))
            self.assertEqual({r["campaign"] for r in rows}, {game.stream.hex()})
            self.assertEqual(
                [(r["turn"], r["text"]) for r in rows if r["role"] == "player"],
                [
                    (0, "  Please take the key!  "),
                    (0, "n"),
                    (0, "/state 0"),
                    (0, "/quit"),
                    (0, "take key"),
                    (1, "/quit"),
                ],
            )
            self.assertIn("Play 'take key'? [y/N] ", [r["text"] for r in rows])
            self.assertIn(
                "You pick up the key.\n", [r["text"] for r in rows if r["turn"] == 1]
            )

    def test_long_output_and_identity(self):
        text = "🧭\x00\n" * 45000
        with (
            BackgroundVideo(self.path) as game,
            BackgroundVideo(self.chat, batch_ms=10) as log,
        ):
            game.record(START, [])
            Transcript(game, log).write("host", text)
        with VideoMemory(self.chat) as log:
            self.assertEqual([m["text"] for m in messages(log)], [text])
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                list(messages([log[0]]))
        with (
            BackgroundVideo(self.path.with_name("other.hevc")) as game,
            BackgroundVideo(self.chat) as log,
        ):
            game.record(START, [])
            with self.assertRaisesRegex(ValueError, "different campaign"):
                Transcript(game, log)

    def test_decision_is_separate_from_resolution(self):
        request = "  Please take the key!  "
        self.run_game(
            "--video-background", [request, "", request, "Y", request, "y", "/quit"]
        )
        with VideoMemory(self.path) as game, VideoMemory(self.chat) as log:
            self.assertEqual(log.event_directory.stats["*chat:take key"][0], 3)
            self.assertEqual(proposal(game, log, "take key")["status"], "declined")
            last = proposal(game, log, "take key", which="last")
            self.assertEqual(last["status"], "accepted")
            self.assertFalse(last["succeeded"])
            self.assertEqual(last["inventory_before"], last["inventory_after"])
            self.assertEqual(proposal(game, log, "drink")["status"], "unknown")
            self.assertEqual(
                proposal(
                    game, log, "ambiguous", model=lambda _: ("take key or drink", 7)
                ),
                {"status": "unknown", "tokens": 7},
            )
            log.event_directory = None
            self.assertEqual(proposal(game, log, "take key", which="last"), last)

    def test_unverified_and_foreign(self):
        other = self.path.with_name("other.hevc")
        with (
            BackgroundVideo(self.path) as game,
            BackgroundVideo(self.chat, batch_ms=10) as log,
        ):
            game.record(START, [])
            transcript = Transcript(game, log)
            transcript.write("host", "Play 'take key'? [y/N] ")
            transcript.write("player", "a" * 4050)
            transcript.write("prompt", "Play 'take key'? [y/N] ")
            transcript.write("player", "y")
        with BackgroundVideo(other) as game:
            game.record(START, [])
        with (
            VideoMemory(self.path) as game,
            VideoMemory(self.chat) as log,
            VideoMemory(other) as foreign,
        ):
            result = proposal(game, log, "take key")
            self.assertEqual(result["status"], "accepted_unverified")
            self.assertEqual(result["request"], "a" * 4050)
            with self.assertRaisesRegex(ValueError, "different campaign"):
                proposal(foreign, log, "take key")

    def test_background_window_applies_to_both_recordings(self):
        for flags, expected in (([], [0, 10]), (["--batch-ms", "50"], [50, 50])):
            with (
                patch(
                    "sys.argv",
                    [
                        "play",
                        "--video-background",
                        "--transcript",
                        *flags,
                        str(self.path),
                    ],
                ),
                patch(
                    "tape.video_background.BackgroundVideo", wraps=BackgroundVideo
                ) as opened,
                patch("builtins.input", side_effect=["look", "/quit"]),
                patch("builtins.print"),
            ):
                main()
            self.assertEqual(
                [call.kwargs["batch_ms"] for call in opened.call_args_list], expected
            )
        with VideoMemory(self.path) as game, VideoMemory(self.chat) as log:
            self.assertEqual(len(game), 3)
            self.assertEqual(
                [m["turn"] for m in messages(log) if m["text"] == "look"], [0, 1]
            )
