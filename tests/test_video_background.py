import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from tape.play import ACTIONS, START, play
from tape.video_background import BackgroundVideo, VideoSnapshot
from tape.video_events import VideoReader
from tape.video_memory import VideoJournal, VideoMemory


class BackgroundTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "game.hevc"

    def test_each_queued_batch_retains_its_own_last_directory(self):
        captured = []
        original = VideoJournal._record_chunk

        def publish(journal, rows, directory, stream):
            captured.append(
                (len(rows), directory.turns, directory.entry("wait", False)[0])
            )
            original(journal, rows, directory, stream)

        with (
            patch.object(VideoJournal, "_record_chunk", publish),
            BackgroundVideo(self.path, full_batches=True, batch_groups=1) as writer,
        ):
            with writer._condition:
                for t in range(115):
                    writer.record({"i": t}, [{"action": "wait", "succeeded": False}])
                self.assertEqual([len(batch.rows) for batch in writer._queue], [64, 51])
            writer.flush()
            writer.record({"i": 115}, [])
        self.assertEqual(captured, [(64, 64, 64), (51, 115, 115), (1, 116, 115)])

    def test_batch_group_limits(self):
        for bad in (0, 32, 1.5, False):
            with self.assertRaises(ValueError):
                BackgroundVideo(self.path, full_batches=True, batch_groups=bad)
        with self.assertRaises(ValueError):
            BackgroundVideo(self.path, batch_groups=4)

    def test_large_batch_after_partial_flush(self):
        with BackgroundVideo(
            self.path, full_batches=True, batch_groups=31, nibbles=True
        ) as writer:
            for i in range(67):
                writer.record({"i": i}, [])
            writer.flush()
            for i in range(67, 67 + 1984):
                writer.record({"i": i}, [{"action": "listen", "label": str(i % 7)}])
            writer.flush()
            self.assertEqual(writer.publications, 2)
            writer.record({"i": 2051}, [])
            with VideoSnapshot(self.path) as snapshot:
                self.assertEqual(snapshot.published, 2051)
                self.assertEqual(
                    snapshot.recall_many([0, 2051, 66, 2050]),
                    writer.recall_many([0, 2051, 66, 2050]),
                )
        with VideoMemory(self.path) as game:
            self.assertEqual([s["i"] for s, _ in game], list(range(2052)))

    def test_large_batch_crash_before_cleanup(self):
        code = """
import os, sys
from tape.video_background import BackgroundVideo
from tape.video_memory import VideoJournal
original = VideoJournal._record_chunk
def publish_and_exit(*args):
    original(*args)
    os._exit(0)
VideoJournal._record_chunk = publish_and_exit
writer = BackgroundVideo(sys.argv[1],full_batches=True,batch_groups=31,nibbles=True)
with writer._condition:
    for i in range(2064):
        writer.record({"i":i},[{"action":"wait","succeeded":False}])
writer.flush()
raise AssertionError("Worker failed to exit")
"""
        subprocess.run([sys.executable, "-c", code, self.path], check=True, timeout=20)
        self.assertEqual(len(list(self.path.parent.glob("*.pending"))), 33)
        with VideoSnapshot(self.path) as snapshot:
            self.assertEqual(snapshot.published, 1984)
            self.assertEqual([s["i"] for s, _ in snapshot], list(range(2064)))
        with BackgroundVideo(self.path) as writer:
            self.assertEqual(len(writer), 2064)
            self.assertEqual(writer.event_directory.entry("wait", False)[0], 2064)
        self.assertFalse(list(self.path.parent.glob("*.pending")))
        with VideoMemory(self.path) as game:
            self.assertEqual([s["i"] for s, _ in game], list(range(2064)))

    def test_visible_while_worker_blocked(self):
        entered = Event()
        release = Event()
        original = VideoJournal._record_chunk

        def stall(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError()
            original(*args)

        with (
            patch.object(VideoJournal, "_record_chunk", stall),
            BackgroundVideo(self.path) as writer,
        ):
            try:
                writer.record(START, [])
                self.assertTrue(entered.wait(5))
                play(writer, "  take coin 🧭  ", "take coin")
                reader = VideoReader(writer, ACTIONS)
                answer = reader.ask("When did I first fail to take the coin?")["answer"]
                self.assertEqual(answer["turn"], 1)
                writer.recall(1)[1].clear()
                self.assertEqual(writer.recall(1)[1][0]["player"], "  take coin 🧭  ")
                self.assertEqual(writer.published, 0)
                self.assertFalse(self.path.exists())
            finally:
                release.set()
            writer.flush()
            self.assertEqual(writer.published, 2)
            with VideoMemory(self.path) as r:
                self.assertEqual(list(writer), list(r))
        self.assertFalse(list(self.path.parent.glob("*.pending")))

    def crash(self, start, window=0):
        code = """
import os,sys,threading
from tape.video_background import BackgroundVideo
from tape.video_memory import VideoJournal
game=BackgroundVideo(sys.argv[1], batch_ms=int(sys.argv[3]))
for i in range(int(sys.argv[2])):
    game.record({"i":i},[])
game.flush()
VideoJournal._record_chunk=lambda *a: threading.Event().wait(20)
for i in range(len(game),len(game)+game.capacity):
    game.record({"i":i},[{"action":"wait","succeeded":False}])
os._exit(0)
"""
        subprocess.run(
            [sys.executable, "-c", code, self.path, str(start), str(window)],
            check=True,
            timeout=15,
        )

    def test_recover_both_buffers_with_default_reader(self):
        self.crash(67, 50)
        with BackgroundVideo(self.path) as game:
            self.assertEqual(len(game), 323)
            self.assertEqual(game.event_directory.entry("wait", False)[0], 256)
            self.assertEqual([s["i"] for s, _ in game], list(range(323)))
        self.assertFalse(list(self.path.parent.glob("*.pending")))

    def test_window_batches_and_explicit_flush(self):
        for invalid in (-1, 1001, 0.1, True):
            with self.assertRaises(ValueError):
                BackgroundVideo(self.path, batch_ms=invalid)
        with BackgroundVideo(self.path, batch_ms=1000) as game:
            with game._condition:
                for i in range(256):
                    game.record({"i": i}, [])
                self.assertEqual(game.peak_pending, 256)
                self.assertEqual([s["i"] for s, _ in game], list(range(256)))
            game.flush()
            self.assertEqual(game.publications, 2)
            self.assertEqual(game.published, 256)
            game.record({"i": 256}, [])
            game.flush()
            self.assertEqual(game.published, 257)
            game.record({"i": 257}, [])
        with VideoMemory(self.path) as archive:
            self.assertEqual([s["i"] for s, _ in archive], list(range(258)))

    def test_window_deadline_publishes_even_without_more_turns(self):
        with BackgroundVideo(self.path, batch_ms=10) as game:
            game.record(START, [])
            with game._condition:
                self.assertTrue(
                    game._condition.wait_for(lambda: game.published == 1, timeout=5)
                )
            with VideoMemory(self.path) as archive:
                self.assertEqual(archive[0], [START, []])

    def test_recover_without_video(self):
        self.crash(0)
        self.assertFalse(self.path.exists())
        with BackgroundVideo(self.path) as writer:
            self.assertEqual(len(writer), 128)
            self.assertEqual(writer[127][0], {"i": 127})

    def test_recover_across_groups_no_duplicates(self):
        self.crash(67)
        with VideoMemory(self.path) as reader:
            self.assertEqual(len(reader), 67)
        with BackgroundVideo(self.path) as writer:
            self.assertEqual(len(writer), 195)
            self.assertEqual(writer.event_directory.entry("wait", False)[0], 128)
            for i in range(195, 420):
                item = {"i": i}
                writer.record(item, [])
                item["i"] = -1
                self.assertEqual(writer[i][0]["i"], i)
                self.assertEqual(writer[i - 130][0]["i"], i - 130)
        with VideoMemory(self.path) as reader:
            self.assertEqual([s["i"] for s, _ in reader], list(range(420)))
        self.assertFalse(list(self.path.parent.glob("*.pending")))

    def test_worker_failure_keeps_pending(self):
        writer = BackgroundVideo(self.path)
        with patch.object(VideoJournal, "_record_chunk", side_effect=OSError("full")):
            writer.record(START, [])
            for method in (writer.flush, writer.close):
                with self.assertRaisesRegex(RuntimeError, "publication failed"):
                    method()
        with BackgroundVideo(self.path) as game:
            self.assertEqual(game[0], [START, []])

    def test_damaged_log_preserved(self):
        self.crash(0)
        log = min(self.path.parent.glob("*.pending"))
        data = log.read_bytes().replace(b'"i":0', b'"i":9')
        log.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "Damaged"):
            BackgroundVideo(self.path)
        self.assertEqual(log.read_bytes(), data)

    def test_exit_between_publication_and_log_cleanup(self):
        code = """
import os,sys
from pathlib import Path
from tape.video_background import BackgroundVideo
game=BackgroundVideo(sys.argv[1])
for i in range(63):
    game.record({"i":i},[])
game.flush()
original=Path.unlink
def crash(path,*a,**kw):
    if path.suffix==".pending":
        os._exit(0)
    original(path,*a,**kw)
Path.unlink=crash
with game._condition:
    for i in range(63,191):
        game.record({"i":i},[])
game.flush()
os._exit(1)
"""
        subprocess.run([sys.executable, "-c", code, self.path], check=True, timeout=15)
        self.assertEqual(len(list(self.path.parent.glob("*.pending"))), 3)
        with VideoMemory(self.path) as video:
            self.assertEqual(len(video), 191)
        with BackgroundVideo(self.path) as game:
            self.assertEqual(len(game), 191)
            game.record({"i": 191}, [])
        with VideoMemory(self.path) as video:
            self.assertEqual([s["i"] for s, _ in video], list(range(192)))
        self.assertFalse(list(self.path.parent.glob("*.pending")))

    def test_compact_groups_share_one_hardware_submission(self):
        import tape.video_memory as video

        with BackgroundVideo(self.path) as writer:
            writer.record({"i": 0}, [])
            writer.flush()
            with patch.object(video, "_compact", wraps=video._compact) as encode:
                with writer._condition:
                    for i in range(1, 129):
                        writer.record({"i": i}, [])
                writer.flush()
                self.assertEqual(encode.call_count, 1)
                self.assertEqual(len(encode.call_args.args[1]), 3)
            self.assertEqual(writer.publications, 2)
            with VideoMemory(self.path) as reader:
                self.assertEqual([s["i"] for s, _ in reader], list(range(129)))
                self.assertEqual(reader.groups, 3)

    def test_mixed_wide_group_in_one_publication(self):
        with BackgroundVideo(self.path) as writer:
            writer.record({"i": 0}, [])
            writer.flush()
            with writer._condition:
                for i in range(1, 129):
                    data = {"i": i}
                    if i == 67:
                        data["text"] = "🧭" * 1800
                    writer.record(data, [])
            writer.flush()
            self.assertEqual(writer.publications, 2)
        with VideoMemory(self.path) as video:
            self.assertEqual(video[67][0]["text"], "🧭" * 1800)
            self.assertEqual([s["i"] for s, _ in video], list(range(129)))
