import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from tape import camera, camera_watch


class Transition(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "captures"
        self.folder = self.root / "trial"
        self.folder.mkdir(parents=True)
        for i, (edge, dark) in enumerate([(200, 80), (100, 80), (130, 40), (150, 80)]):
            image = Image.new("L", (32, 8), 200)
            image.paste(edge, (16, 0, 24, 8))
            image.paste(dark, (24, 0, 32, 8))
            image.save(self.folder / f"{i}.jpg", quality=100)
        self.path = self.root / "trial.json"
        self.path.write_text(
            json.dumps(
                {
                    "ok": True,
                    "frames": {"folder": "trial", "count": 4, "t_ms": [0, 10, 20, 30]},
                    "serial": {"text": ""},
                }
            )
        )
        self.cfg = {
            "pattern": "trial*.json",
            "size": [32, 8],
            "crop": [0, 0, 32, 8],
            "count": 4,
            "window": [1, 3],
            "before": 1,
            "after": 1,
        }

    def test_measurement_and_time(self):
        self.assertNotIn("transition", camera.inspect(self.path, {}))
        result = camera.inspect(self.path, {}, profile=self.cfg)["transition"]
        self.assertEqual(
            result["edge_overshoot"],
            {"value": 25.0, "frame_index": 1, "pixels": 64, "t_ms": 10},
        )
        self.assertEqual(
            result["held_black_overshoot"],
            {"value": 20.0, "frame_index": 2, "pixels": 64, "t_ms": 20},
        )
        with (
            patch("tape.transition.measure", side_effect=AssertionError),
            self.assertRaises(ValueError),
        ):
            camera.inspect(
                self.path, {}, profile=self.cfg, expected=("wrong", "wrong", 4)
            )

    def test_reject_incompatible_sequences(self):
        for change in [
            {"window": [0, 1]},
            {"size": [40, 8]},
            {"count": 3},
            {"before": True},
            {"crop": [0, 0, 90, 8]},
            {"crop": [0, 0, 8, 8]},
        ]:
            result = camera.inspect(self.path, {}, profile=self.cfg | change)
            self.assertEqual(result["transition"]["status"], "unavailable")
        (self.folder / "2.jpg").write_bytes(b"\xff\xd8bad")
        self.assertEqual(
            camera.inspect(self.path, {}, profile=self.cfg)["transition"]["status"],
            "unavailable",
        )

    def test_watch_profile_activation(self):
        for k, v in [
            ("projects", {"book": "/book"}),
            (
                "camera-watch",
                {"book": {"workspace": "/book", "directory": str(self.root)}},
            ),
        ]:
            (self.home / (k + ".json")).write_text(json.dumps(v))
        camera_watch.poll(self.home, "book")
        (self.home / "camera-transition.json").write_text(
            json.dumps({"directory": str(self.root), "profile": self.cfg})
        )
        self.assertEqual(camera_watch.poll(self.home, "book")["changed"], 1)
        self.assertEqual(camera_watch.poll(self.home, "book")["cached"], 1)
        (row,) = camera_watch.browse(self.home, "book")["rows"]
        self.assertEqual(row["previous"]["changed"], ["transition"])
        self.assertEqual(row["record"]["transition"]["status"], "measured")
