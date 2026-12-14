from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.video_background import BackgroundVideo, VideoSnapshot, pending_logs


class SnapshotTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "game.hevc"

    def test_log_only_and_pinned_mixed_read(self):
        with self.assertRaises(FileNotFoundError):
            VideoSnapshot(self.path)
        with self.assertRaises(ValueError):
            BackgroundVideo(self.path, full_batches=True, batch_ms=1)
        with BackgroundVideo(self.path, full_batches=True, centered=True) as writer:
            for i in range(127):
                writer.record({"i": i}, [])
            with VideoSnapshot(self.path) as first:
                self.assertFalse(self.path.exists())
                self.assertEqual(first.stream, writer.stream)
                writer.record({"i": 127}, [])
                with writer._condition:
                    self.assertTrue(
                        writer._condition.wait_for(
                            lambda: writer.published == 128, timeout=5
                        )
                    )
                self.assertEqual(len(first), 127)
                self.assertEqual(first[126][0]["i"], 126)
                with self.assertRaises(IndexError):
                    first.recall_many([0, 127])
            for i in range(128, 222):
                writer.record({"i": i}, [{"action": "wait", "succeeded": True}])
            with VideoSnapshot(self.path) as snap:
                self.assertEqual(snap.published, 128)
                self.assertEqual(snap.event_directory.entry("wait", True)[0], 94)
                writer.flush()
                writer.record({"i": 222}, [])
                self.assertEqual(len(snap), 222)
                snap[130][0].clear()
                order = [130, 65, 0, 221, 65]
                self.assertEqual([s["i"] for s, _ in snap.recall_many(order)], order)
                with self.assertRaises(IndexError):
                    snap[True]
            with self.assertRaises(ValueError):
                snap[0]
        with VideoSnapshot(self.path) as final:
            self.assertEqual(final.published, 223)
            self.assertEqual(final[222][0]["i"], 222)

    def test_publication_during_pin(self):
        with BackgroundVideo(self.path, full_batches=True) as writer:
            for i in range(63):
                writer.record({"i": i}, [])
            writer.flush()
            writer.record({"i": 63}, [])
            original = Path.read_bytes

            def race(path):
                data = original(path)
                writer.flush()
                return data

            with (
                patch.object(Path, "read_bytes", race),
                VideoSnapshot(self.path) as snap,
            ):
                self.assertEqual(snap.published, 64)
                self.assertEqual(snap[63][0]["i"], 63)

    def test_partial_append_and_conflicting_overlap(self):
        with BackgroundVideo(self.path, full_batches=True) as writer:
            writer.record({"i": 0}, [])
            writer.flush()
            writer.record({"i": 1}, [])
            _, log = pending_logs(self.path)[0]
            raw = log.read_bytes()
            with log.open("ab") as f:
                f.write(b"unfinished")
            with VideoSnapshot(self.path) as snap:
                self.assertEqual(len(snap), 2)
                self.assertEqual(snap[1][0]["i"], 1)
            log.write_bytes(raw.replace(b'"i":0', b'"i":9'))
            with self.assertRaisesRegex(ValueError, "Damaged"):
                VideoSnapshot(self.path)
            from hashlib import sha256

            _, body = log.read_bytes().split(b" ", 1)
            changed, _ = body.split(b"\n", 1)
            log.write_bytes(sha256(changed).hexdigest().encode() + b" " + body)
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                VideoSnapshot(self.path)
            log.write_bytes(raw)
