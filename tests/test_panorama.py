from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from tape.panorama import sector, views


class PanoramaTests(TestCase):
    def setUp(self):
        self.frame = np.tile(np.arange(16), (8, 1))

    def test_seam_and_heading_wrap(self):
        for heading in (-180, 180, 540):
            self.assertEqual(sector(self.frame, heading)[0].tolist(), [14, 15, 0, 1])
        self.assertEqual(sector(self.frame, -90)[0].tolist(), [2, 3, 4, 5])
        self.assertEqual(sector(self.frame, 90)[0].tolist(), [10, 11, 12, 13])
        np.testing.assert_array_equal(sector(self.frame, 0, 360), self.frame)

    def test_shared_turn_and_independent_copies(self):
        reader = Mock()
        reader.recall.return_value = self.frame
        first, second, third = views(reader, 32, [0, 180, 0])
        reader.recall.assert_called_once_with(32)
        first[:] = 0
        second[:] = 0
        self.assertEqual(third[0].tolist(), [6, 7, 8, 9])
        self.assertEqual(self.frame[0].tolist(), list(range(16)))

    def test_invalid_angles_and_shape(self):
        for span in (0, 1, 361, float("nan")):
            with self.assertRaises(ValueError):
                sector(self.frame, 0, span)
        with self.assertRaises(ValueError):
            sector(self.frame, float("inf"))
        with self.assertRaises(ValueError):
            sector(self.frame[:4], 0)


class EventViewTests(TestCase):
    def setUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from tape.grid_journal import GridJournal, GridSnapshot
        from tape.journal import JournalReader
        from tape.play import START

        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "room.db"
        events = [
            {
                "action": "look",
                "player": "private text",
                "outcome": "ok",
                "succeeded": True,
            }
        ]
        frames = np.zeros((3, 64, 128), np.uint8)
        frames[1, :, :16] = 27
        frames[1, :, -16:] = 241
        frames[2] = 127
        with GridJournal(path, (64, 128), codec="zstd") as game:
            game.append(
                [(START, []), (START, events), (START, events)],
                frames,
                np.zeros((3, 1, 1, 2), np.int32),
            )
        self.game = GridSnapshot(path)
        self.addCleanup(self.game.close)
        self.reader = JournalReader(self.game, ["look"])
        self.inspect = Mock(return_value=("readout", 71))

    def test_only_requested_view_reaches_vision(self):
        from tape.panorama import inspect_event

        response = inspect_event(
            self.reader, "my first look", 180, "Describe this", inspect=self.inspect
        )
        self.assertEqual(response["record"]["turn"], 1)
        self.assertEqual(response["record"]["player_text"], "private text")
        self.assertEqual(response["interpretation"], "readout")
        image, question = self.inspect.call_args.args
        self.assertEqual(question, "Describe this")
        pixels = np.asarray(image)
        self.assertEqual(pixels.shape, (512, 256, 3))
        self.assertTrue((pixels[:, :128] == 241).all())
        self.assertTrue((pixels[:, 128:] == 27).all())

    def test_missing_and_ambiguous_have_no_vision_request(self):
        from tape.panorama import inspect_event

        for clause in ("my third look", "when I looked"):
            result = inspect_event(
                self.reader,
                clause,
                180,
                "Describe this",
                choose=lambda *a, **kw: ("event_context", {"action": "look"}, 1),
                inspect=self.inspect,
            )
            self.assertNotEqual(result["status"], "ok")
        self.inspect.assert_not_called()
        self.assertEqual(self.game.grid.decoded_frames, 0)
