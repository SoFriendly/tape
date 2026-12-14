from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.dm import ArchiveTicks, read_tick
from tape.spatial import (
    CODECS,
    LAYOUTS,
    SpatialBlock,
    SpatialEncoder,
    SpatialHistory,
    _decode_video,
    write_history,
)


class SpatialTests(TestCase):
    def test_layouts(self):
        rows = []
        for i in range(135):
            state = {str(k): i % (k + 2) for k in range(24)}
            state["nested"] = [True, 1, "雪", {"stamp": i}]
            if i % 4:
                state["missing"] = [None, False, "", 0][i % 4]
            rows.append([state, [{"action": "tick", "i": i}]])
        for mode in CODECS:
            for layout in LAYOUTS:
                with (
                    self.subTest(mode=mode, layout=layout),
                    SpatialEncoder(mode, layout) as encoder,
                ):
                    data = encoder.encode(rows)
                    block = SpatialBlock(data)
                    for i, row in enumerate(rows):
                        self.assertEqual(block.recall(i), row)
                    self.assertIs(block.recall(1)[0]["missing"], False)
                    self.assertNotIn("missing", block.recall(0)[0])
                    with self.assertRaises(ValueError):
                        SpatialBlock(data[:-1])
                    with self.assertRaises(IndexError):
                        block.recall(-1)

    def test_constant_and_events(self):
        rows = [[{}, []], [{}, [["opened", 1], ["closed", 2]]]]
        with SpatialEncoder() as encoder:
            block = SpatialBlock(encoder.encode(rows))
            self.assertIsNone(encoder.encoder)
            self.assertEqual(block.recall(1), rows[1])
            with self.assertRaises(ValueError):
                encoder.encode([])

    def test_residual(self):
        def flipped(*args):
            result = _decode_video(*args)
            result[0, 0, 0] ^= 128
            return result

        rows = [[{"x": i}, []] for i in range(68)]
        with (
            patch("tape.spatial._decode_video", flipped),
            SpatialEncoder(layout="fold") as encoder,
        ):
            payload = encoder.encode(rows)
            block = SpatialBlock(payload)
            self.assertGreater(block.repair_bytes, 0)
            self.assertEqual([block.recall(i) for i in range(len(rows))], rows)
        # A different decoder reconstruction must fail closed.
        with self.assertRaises(ValueError):
            SpatialBlock(payload)

    def test_verified_lookup(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "world.cart"
            write_history(path, [[{"hp": 9}, []], [{"hp": 7}, ["fall"]]])
            source = ArchiveTicks(path)

            def query(tick, field):
                return read_tick(
                    source,
                    f"At tick {tick}",
                    concept="campaign",
                    fields=["hp", "log"],
                    model=lambda prompt: (field, 1),
                )[0]

            self.assertEqual(query(1, "hp")["value"], {"hp": 7})
            self.assertEqual(query(1, "log")["value"], {"log": ["fall"]})
            self.assertEqual(source.blocks_read, 1)
            self.assertGreater(source.video_bytes, 0)
            self.assertIsNone(query(2, "hp"))

    def test_random_access(self):
        def source():
            state = {"items": []}
            for i in range(275):
                state["items"].append(i)
                yield state, [{"turn": i}]

        with TemporaryDirectory() as folder:
            path = Path(folder) / "demo.cart"
            write_history(
                path, source(), interval=65, layout="fold", quality=100, amplitude=4
            )
            with SpatialHistory(path) as reader:
                self.assertEqual(len(reader), 275)
                self.assertEqual(reader.blocks_read, 0)
                for i in (274, 260, 0, 64, 65, 130, 195):
                    state, events = reader.recall(i)
                    self.assertEqual(state["items"], list(range(i + 1)))
                    self.assertEqual(events, [{"turn": i}])
                    state["items"].clear()
                self.assertEqual(reader.blocks_read, 5)
                self.assertRaises(IndexError, reader.recall, 275)
            self.assertRaises(ValueError, reader.recall, 0)
            data = path.read_bytes()
            with self.assertRaises(ValueError):
                write_history(path, [[{1: "non-string"}, []]])
            self.assertEqual(path.read_bytes(), data)
            path.write_bytes(data[:-2])
            with self.assertRaises(ValueError):
                SpatialHistory(path)
            path.write_bytes(data[:38] + bytes([data[38] ^ 1]) + data[39:])
            with SpatialHistory(path) as reader:
                self.assertEqual(reader.recall(274)[1], [{"turn": 274}])
                with self.assertRaises(ValueError):
                    reader.recall(0)
