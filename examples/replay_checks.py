"""Portable reproduction of the actual relative-offset regression in VideoReader."""

import unittest
from unittest.mock import patch

from tape.campaign import Campaign
from tape.play import ACTIONS, START, play
from tape.video_events import VideoReader


class Regression(unittest.TestCase):
    def setUp(self):
        game = Campaign()
        game.event_directory = None
        game.record(START, [])
        for command in ("take coin", "drink", "go well", "take coin", "drop coin"):
            play(game, command, command)
        self.reader = VideoReader(
            game, ACTIONS, inventory_items=("potion", "coin"), locations=START["world"]
        )
        self.enterContext(
            patch(
                "tape.video_events.qwen",
                side_effect=lambda prompt: (
                    "drink" if "drank" in prompt else "take coin",
                    100,
                ),
            )
        )
        self.enterContext(patch("tape.recall.qwen", return_value=("drink", 100)))

    def test_state_on_either_side_of_success(self):
        a = self.reader.ask(
            "What items were at the well one turn after I first picked up the coin?"
        )["answer"]
        self.assertEqual((a["turn"], a["anchor"], a["value"]), (5, 4, ["coin"]))

    def test_unranked(self):
        a = self.reader.ask("Where was I one turn before I drank a potion?")["answer"]
        self.assertEqual((a["turn"], a["anchor"], a["value"]), (1, 2, "inn"))
