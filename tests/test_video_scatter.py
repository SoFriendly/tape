from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import video_memory as video
from tape.video_background import BackgroundVideo
from tape.video_memory import GROUP, VideoBuffer, VideoMemory, save_video


def row(turn):
    return [{"player": {"hp": turn}}, [{"player": f"  row {turn} 🧭  "}]]


class ScatterTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "scatter.hevc"

    def test_order_cache_duplicates_and_limits(self):
        rows = [row(i) for i in range(36 * GROUP)]
        save_video(self.path, rows, shared=True, batch_size=16)
        turns = [2240, 130, 129, 130, *range(34 * GROUP, -1, -GROUP)]
        with (
            VideoMemory(self.path) as game,
            patch.object(video, "vt_decode_y10", wraps=video.vt_decode_y10) as decode,
        ):
            result = game.recall_many(iter(turns))
            self.assertEqual(result, [rows[t] for t in turns])
            self.assertEqual(
                [call.kwargs["expected_frames"] for call in decode.call_args_list],
                [32, 3],
            )
            result[1][0].clear()
            self.assertEqual(result[3], rows[130])
            self.assertEqual(game.recall_many([]), [])
            decode.reset_mock()
            for bad in (True, 1.0, -1, len(rows)):
                with self.assertRaises(IndexError):
                    game.recall_many([22, bad])
            decode.assert_not_called()

    def test_parallel_split_read_order_errors_and_close(self):
        for invalid in (True, 0, 5, 2.0):
            with self.assertRaises(ValueError):
                VideoMemory(self.path, decode_workers=invalid)
        rows = [row(i) for i in range(36 * GROUP + 1)]
        with BackgroundVideo(self.path, full_batches=True, nibbles=True) as writer:
            for pair in rows:
                writer.record(*pair)
        turns = [len(rows) - 1, 1, *range(35 * GROUP, -1, -GROUP), 0, 65]
        expected = [rows[i] for i in turns]
        native = video.vt_decode_y10

        def corrupt(*args, **kwargs):
            y = native(*args, **kwargs)
            y[-1, 8, 1] = 1023
            return y

        for workers in (2, 4):
            with VideoMemory(self.path, decode_workers=workers) as game:
                self.assertEqual(game.recall_many(turns), expected)
                with (
                    patch.object(video, "vt_decode_y10", corrupt),
                    self.assertRaises(ValueError),
                ):
                    game.recall_many(turns)
                self.assertEqual(game.recall_many(turns), expected)
                self.assertEqual(
                    game.recall_many([5, 3, 5]), [rows[5], rows[3], rows[5]]
                )
                pool = game._decode_pool
            with self.assertRaises(RuntimeError):
                pool.submit(int, 1)

    def test_batch_corruption_fails(self):
        save_video(self.path, [row(i) for i in range(4 * GROUP)], shared=True)
        original = video.vt_decode_y10

        def tamper(*args, **kwargs):
            frames = original(*args, **kwargs)
            frames[1, 1, 8] ^= 1
            return frames

        with VideoMemory(self.path) as game:
            with (
                patch.object(video, "vt_decode_y10", tamper),
                self.assertRaisesRegex(ValueError, "changed pixels"),
            ):
                game.recall_many([5, 69, 130])
            self.assertEqual(
                game.recall_many([5, 69, 130]), [row(t) for t in [5, 69, 130]]
            )

    def test_staged_mixed_groups(self):
        rows = [row(i) for i in range(260)]
        rows[87][1][0]["player"] = "large" * 10000
        turns = [1, 65, 258, 87, 129, 193, 65, 0]
        with VideoBuffer(staged=True) as game:
            for pair in rows:
                game.record(*pair)
            game.recall(0)
            self.assertEqual(game.recall_many(turns), [rows[t] for t in turns])
            self.assertIsNone(game.reader.parts[-1])
            game.record(*row(260))
            game.save(self.path)
        with VideoMemory(self.path) as game:
            self.assertEqual(
                game.recall_many(turns + [260]), [rows[t] for t in turns] + [row(260)]
            )

    def test_background_mix_of_published_and_pending(self):
        with BackgroundVideo(self.path) as game:
            for t in range(320):
                game.record(*row(t))
            game.flush()
            with game._condition:
                for t in range(320, 350):
                    game.record(*row(t))
                turns = [349, 0, 115, 323, 200, 124, 349]
                self.assertEqual(game.recall_many(turns), [row(t) for t in turns])
                self.assertEqual(game.published, 320)
        with self.assertRaises(ValueError):
            game.recall_many([0])
