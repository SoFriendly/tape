"""Exact sparse ingestion across checkpoint boundaries."""

import json
import random
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape.deltas import DeltaWriter
from tape.spatial import SpatialHistory


class DeltaTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "updates.cart"

    def test_timeline_keyframes(self):
        updates = [
            (0, {"item": "ring"}, [], []),
            (63, {"gold": 3}, [], []),
            (64, {}, [], ["failed", "retry"]),
            (4095, {}, ["item"], []),
            (4096, {"item": None}, [], ["found"]),
            (4160, {"gold": 0}, [], []),
        ]
        with DeltaWriter(layout="timeline") as writer:
            writer.write(self.path, updates, ticks=4161)
        with SpatialHistory(self.path) as history:
            self.assertEqual(history.recall(4160), [{"item": None, "gold": 0}, []])
            self.assertEqual(history.blocks_read, 1)
            self.assertEqual(
                history.recall(4096), [{"item": None, "gold": 3}, ["found"]]
            )
            self.assertEqual(history.recall(4095), [{"gold": 3}, []])
            self.assertEqual(history.recall(64)[1], ["failed", "retry"])
            self.assertEqual(history.recall(63), [{"item": "ring", "gold": 3}, []])
            self.assertEqual(history.blocks_read, 2)
            self.assertEqual(history.recall(4159), [{"item": None, "gold": 3}, []])
            self.assertEqual(history.blocks_read, 3)

    def test_sparse_history(self):
        items = ["key"]
        log = [{"kind": "opening", "note": "👋"}]

        def updates():
            yield 1, {"items": items, "v": None}, [], log
            items.clear()
            log[0]["note"] = "changed"
            yield 2, {}, [], log
            yield 3, {}, [], ["a", "b"]
            yield 4, {"v": False}, ["items"], []
            yield 13, {"v": 0}, [], []
            yield 16, {"v": -0.0}, [], []
            yield 17, {"v": None}, [], [{"ok": 1}, {"ok": 2}]

        with DeltaWriter() as writer:
            writer.write(self.path, updates(), ticks=22, interval=4)
            with SpatialHistory(self.path) as reader:
                self.assertEqual(reader.recall(21), [{"v": None}, []])
                self.assertEqual(reader.recall(0), [{}, []])
                self.assertEqual(
                    reader.recall(1),
                    [
                        {"items": ["key"], "v": None},
                        [{"kind": "opening", "note": "👋"}],
                    ],
                )
                self.assertEqual(reader.recall(2)[1][0]["note"], "changed")
                self.assertEqual(reader.recall(3)[1], ["a", "b"])
                self.assertEqual(reader.recall(4), [{"v": False}, []])
                self.assertIs(reader.recall(12)[0]["v"], False)
                self.assertIs(type(reader.recall(13)[0]["v"]), int)
                self.assertEqual(json.dumps(reader.recall(16)[0]["v"]), "-0.0")
                self.assertEqual(reader.recall(17)[1], [{"ok": 1}, {"ok": 2}])
            session = writer.encoder
            before = session.batches
            writer.write(self.path, [(2, {"name": "one"}, [], [])], ticks=4096)
            self.assertIs(writer.encoder, session)
            self.assertEqual(session.batches, before + 1)

    def test_randomized_equivalence(self):
        rng = random.Random(122)
        state = {}
        keys = ["v", "a", "雪", "x", "bool", "mode", "now"]
        choices = [1, True, None, False, -0.0, "", ["map", {}], {"n": 2}, 0, "\x00"]
        rows = []
        updates = []
        for i in range(4124):
            log = []
            if rng.random() < 0.4:
                changed = {}
                removed = []
                key = rng.choice(keys)
                if rng.random() < 0.2:
                    state.pop(key, None)
                    removed.append(key)
                else:
                    changed[key] = state[key] = rng.choice(choices)
                if i % 2:
                    log = [{"tick": i, "msg": f"编号{i:05d}"}]
                updates.append((i, changed, removed, log))
            rows.append([state.copy(), log])
        for codec in ("hevc", "zstd", "xor"):
            with DeltaWriter(codec) as writer:
                writer.write(self.path, iter(updates), ticks=len(rows))
            with SpatialHistory(self.path) as reader:
                for i, row in enumerate(rows):
                    self.assertEqual(
                        json.dumps(reader.recall(i), sort_keys=True),
                        json.dumps(row, sort_keys=True),
                    )

    def test_atomic_failure_and_empty(self):
        with DeltaWriter() as writer:
            writer.write(self.path, [], ticks=6)
            self.assertIsNone(writer.encoder)
            with SpatialHistory(self.path) as reader:
                self.assertEqual(reader.recall(5), [{}, []])
            original = self.path.read_bytes()
            for bad in [
                (5, {}, [], []),
                (0, {}, [], []),
                (2, {"z": 1}, ["z"], []),
                (2, {"x": {3: "x"}}, [], []),
                (2, {}, [], [{2: 4}]),
            ]:
                with self.assertRaises(ValueError):
                    writer.write(
                        self.path, [(1, {"a": 1}, [], []), bad], ticks=5, interval=2
                    )
                self.assertEqual(original, self.path.read_bytes())
            with (
                patch("tape.transitions._Values.matches", return_value=False),
                self.assertRaises(ValueError),
            ):
                writer.write(self.path, [(0, {"name": "a"}, [], [])], ticks=3)
            self.assertEqual(original, self.path.read_bytes())
