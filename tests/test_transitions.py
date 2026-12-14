import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape.spatial import (
    HEADER,
    SpatialBlock,
    SpatialEncoder,
    SpatialHistory,
    write_history,
)
from tape.transitions import _pack, _Values


class TransitionTests(TestCase):
    def test_number_template(self):
        items = [
            f"move // 🥾 {i:04d} // {i * -18.5}\x00" if i % 3 else f"door {i} open"
            for i in range(51)
        ]
        values = [json.dumps(v, ensure_ascii=False) for v in items]
        spec = _pack(values)
        self.assertEqual(spec[0], "template")
        restored = _Values(spec)
        self.assertEqual(
            [restored[i] for i in reversed(range(len(restored)))], values[::-1]
        )

    def test_event_only_and_mixed(self):
        for dense in (False, True):
            rows = []
            for i in range(275):
                event = {
                    "ticket": f"a{i:06d}",
                    "reason": "closed" if i % 3 else "ok",
                    "nested": [i, None],
                }
                log = [event] if dense else ([] if i % 5 else [event, ["fall", i]])
                rows.append([{"constant": "world"}, log])
            for codec in ("hevc", "xor", "zstd"):
                with SpatialEncoder(
                    layout="changes", codec=codec, quality=100, amplitude=4
                ) as enc:
                    block = SpatialBlock(enc.encode(rows))
                    self.assertEqual(
                        bool(block.video_bytes), not dense and codec == "hevc"
                    )
                    block.verify(rows)
                    for i in range(len(rows) - 1, -1, -1):
                        self.assertEqual(block.recall(i), rows[i])
                    block.recall(0)[1][0]["nested"].clear()
                    self.assertEqual(block.recall(0), rows[0])
                    rows[-1][1].append("wrong")
                    self.assertRaises(ValueError, block.verify, rows)
                    rows[-1][1].pop()

    def test_types_events_and_fixed_integers(self):
        variants = [0, False, "", None, True, 1, 1.0, -0.0, "\x00", {"a": [1, True]}]
        rows = []
        for i in range(521):
            state = {"counter": (i // 2) * -33, "other": i % 2}
            if i % 11 != 10:
                state["different"] = variants[i % 11]
            log = [f"Visit {i // 7} on tick {i}"] if i % 3 else []
            rows.append([state, log])
        with TemporaryDirectory() as d:
            path = Path(d) / "x"
            write_history(path, iter(rows), interval=129, layout="changes")
            with SpatialHistory(path) as tape:
                for i, row in enumerate(rows):
                    self.assertEqual(
                        json.dumps(tape.recall(i), sort_keys=True),
                        json.dumps(row, sort_keys=True),
                    )

    def test_one_frame_and_multiple_frames_use_identical_change_bits(self):
        rows = [
            [{"id": i // 3, "a": i % 2, "b": i // 8}, [i] if i % 5 == 0 else []]
            for i in range(4085)
        ]
        blobs = []
        for layout in ("changes", "page"):
            with SpatialEncoder("zstd", layout) as encoder:
                blob = encoder.encode(rows)
                blobs.append(blob[32 + HEADER.size :])
        self.assertEqual(blobs[0], blobs[1])
        with SpatialEncoder("hevc", "page", 100, 4) as encoder:
            block = SpatialBlock(encoder.encode(rows))
            self.assertEqual(encoder.encoder.batches, 1)
            self.assertGreater(encoder.encoder.height, 64)
            block.verify(rows)
            self.assertEqual(block.recall(4084), rows[-1])

    def test_large_numeric_differences_and_sparse_logs(self):
        rows = []
        for i in range(144):
            x = 999999999999999 - i if i % 2 else i
            rows.append(
                [{"variable": i // 4}, [f"index {i} code {x:015d}"] if i % 7 else []]
            )
        with SpatialEncoder("zstd", "page") as encoder:
            block = SpatialBlock(encoder.encode(rows))
            self.assertEqual([block.recall(i) for i in range(len(rows))], rows)
        with SpatialEncoder("zstd", "changes") as encoder:
            block = SpatialBlock(encoder.encode([[{}, []]]))
            self.assertEqual(block.recall(0), [{}, []])

    def test_repeated_change_mask(self):
        rows = [[{"turn": i, "even": i % 2 == 0}, []] for i in range(4096)]
        with SpatialEncoder(layout="changes", quality=100, amplitude=4) as enc:
            blob = enc.encode(rows)
            block = SpatialBlock(blob)
            self.assertGreater(block.video_bytes, 0)
            self.assertEqual(block.recall(4095), rows[-1])
            self.assertEqual(block.recall(0), rows[0])
            self.assertRaises(ValueError, SpatialBlock, blob[:-1])
