from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zlib import crc32

from tape import video_signatures as signatures
from tape.campaign import dump
from tape.recall import fields
from tape.video_background import BackgroundVideo, VideoSnapshot
from tape.video_events import EventDirectory, VideoReader
from tape.video_memory import VideoMemory


def events(t):
    return [
        {"npc": "Mira", "detail": {"kind": "gift"}, "succeeded": False},
        {"npc": "Orin", "detail": {"kind": "gift"}, "succeeded": True},
        {
            "npc": "Mira",
            "detail": {"kind": "gift" if t in (8, 128, 193) else "look"},
            "succeeded": True,
        },
    ]


WHERE = {"npc": "Mira", "detail.kind": "gift", "succeeded": True}


class EventSignatureTests(TestCase):
    def test_live_reopen_and_same_event(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "game.hevc"
            with BackgroundVideo(path, full_batches=True, word_index=True) as writer:
                for i in range(193):
                    writer.record({"turn": i}, events(i))
                writer.flush()
            with BackgroundVideo(path, full_batches=True) as writer:
                writer.record({"turn": 193}, events(193))
                with VideoSnapshot(path) as snapshot:
                    reader = VideoReader(snapshot)
                    self.assertEqual(reader.find_event(WHERE, "count").value, 3)
                    self.assertEqual(reader.find_event(WHERE, "last").turn, 193)
            with VideoMemory(path) as game:
                self.assertIsNotNone(game.event_directory.word_filters)
                reader = VideoReader(game)
                with patch.object(game, "recall_many", wraps=game.recall_many) as batch:
                    self.assertEqual(reader.find_event(WHERE).status, "ambiguous")
                    batch.assert_called_once_with((8, 128, 193))
                self.assertEqual(reader.find_event(WHERE, "first").turn, 8)
                self.assertEqual(reader.find_event(WHERE, "second").turn, 128)
                self.assertEqual(reader.find_event({"npc": "Mira"}, "count").value, 388)
                self.assertEqual(
                    reader.find_event({"npc": "Orin", "succeeded": False}).status,
                    "unknown",
                )

    def test_projected_reopen_and_exact_reference(self):
        def tagged(i):
            row = events(i)
            for j, event in enumerate(row):
                event["detail"]["ref"] = f"{i}-{j}"
            return row

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "refs.hevc"
            with BackgroundVideo(path, full_batches=True, word_index=True) as writer:
                for i in range(128):
                    writer.record({"turn": i}, tagged(i))
            with BackgroundVideo(path, full_batches=True) as writer:
                writer.record({"turn": 128}, tagged(128))
            with VideoMemory(path) as game:
                reader = VideoReader(game)
                table = game.event_directory.signatures
                self.assertEqual(signatures.candidates(table, WHERE), (8, 128))
                self.assertIsNone(signatures.candidates(table, {"npc": "Mira"}))
                for ref in ("8-2", "128-2"):
                    query = {**WHERE, "detail.ref": ref}
                    self.assertEqual(
                        reader.find_event(query).turn, int(ref.split("-")[0])
                    )
                self.assertEqual(
                    reader.find_event({**WHERE, "detail.ref": "8-0"}).status, "unknown"
                )
                self.assertEqual(reader.find_event({"detail.ref": "11-1"}).turn, 11)

    def test_compatible_paths_and_hashes(self):
        path = 'é".\\\n'
        events = [
            None,
            [],
            {},
            42,
            {
                "detail": {path: '🌙\x00\r\n\\"', "empty": {}, "items": [1, 2]},
                "player": {"npc": "Mira"},
            },
            {"": {"": 0}, "outcome": "ok", "succeeded": True},
            {"a.b": 0, "a": {"b": 1}},
            {"action": "look", "succeeded": False},
        ]
        directory = EventDirectory()
        directory.add(0, {}, events)
        expected = {"state"}
        for event in events:
            expected.update(k for k, _ in fields(event, "event"))
        self.assertEqual(directory.paths, expected)
        for event in (events[4], events[5], events[6]):
            codes = set()
            for field, value in fields(event, "event"):
                name = field[6:]
                if not signatures._indexed(name) or isinstance(value, (dict, list)):
                    continue
                codes.add(crc32(dump((name, value)).encode()))
            self.assertEqual(directory.signatures[frozenset(codes)], (0,))

    def test_paths_continue_after_overflow(self):
        directory = EventDirectory()
        directory.add(
            0, {}, [{**{str(i): i for i in range(12)}, "final": {"late": "value"}}]
        )
        directory.add(1, {}, [{"extra": {"later": True}}])
        self.assertIsNone(directory.signatures)
        self.assertIn("event.final.late", directory.paths)
        self.assertIn("event.extra.later", directory.paths)

    def test_type_and_negative_zero(self):
        d = EventDirectory()
        for i, v in enumerate([False, 0, 0.0, -0.0, None, "0"]):
            d.add(i, {}, [{"v": v}])
        for v, expected in [
            (False, (0,)),
            (0, (1,)),
            (-0.0, (2, 3)),
            (None, (4,)),
            ("0", (5,)),
        ]:
            self.assertEqual(signatures.candidates(d.signatures, {"v": v}), expected)

    def test_overflow_and_budget_fallback(self):
        d = EventDirectory()
        for i in range(128):
            d.add(i, {}, events(i))
        data = d.encode()
        self.assertIn(b"ES1", data)
        self.assertEqual(EventDirectory.decode(data, 128).signatures, d.signatures)
        short = d.encode(len(d.encode(0)) + 5)
        self.assertNotIn(b"ES1", short)
        older = EventDirectory.decode(short, 128)
        self.assertIsNone(older.extended(128, {}, events(128)).signatures)
        copy = d.extended(128, {}, events(128))
        self.assertEqual(signatures.candidates(d.signatures, WHERE), (8,))
        self.assertEqual(signatures.candidates(copy.signatures, WHERE), (8, 128))
        for i in range(128, 170):
            d.add(i, {}, [{"v": i}])
        self.assertEqual(signatures.candidates(d.signatures, WHERE), (8,))
        self.assertIsNone(signatures.candidates(d.signatures, {"v": 160}))
        self.assertIn(b"ES2", d.encode())
        distinct = EventDirectory()
        for i in range(70):
            distinct.add(i, {}, [{"serial": i}])
        self.assertIsNone(distinct.signatures)
        self.assertNotIn(b"ES2", distinct.encode())
        too_wide = EventDirectory()
        too_wide.add(0, {}, [{str(i): i for i in range(9)}])
        self.assertIsNone(too_wide.signatures)

    def test_collisions_cannot_create_matches(self):
        with (
            patch.object(signatures, "_code", return_value=17),
            TemporaryDirectory() as tmp,
        ):
            path = Path(tmp) / "game.hevc"
            with BackgroundVideo(path, full_batches=True) as writer:
                for i in range(70):
                    writer.record({}, [{"npc": "Mira" if i == 12 else "Orin"}])
            with VideoMemory(path) as game:
                self.assertIsNone(
                    signatures.candidates(
                        game.event_directory.signatures, {"npc": "Mira"}
                    )
                )
                reader = VideoReader(game)
                self.assertEqual(reader.find_event({"npc": "Mira"}).turn, 12)
                self.assertEqual(reader.find_event({"npc": "nobody"}).status, "unknown")

    def test_reject_malformed_tables(self):
        valid = signatures.encode({frozenset((1, 2)): (3, 7)})
        for end in range(3, len(valid)):
            with self.assertRaises(ValueError):
                signatures.decode(valid[:end], 8)
        for data in [
            valid,
            b"ES1\x00",
            b"ES1\x01\x09\x00",
            b"ES1\x01\x00\x02\x01\x00\x01\x00",
        ]:
            with self.assertRaises(ValueError):
                signatures.decode(data, 7)
