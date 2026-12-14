"""Ask a question across published video and complete pending turns."""

import argparse
from pathlib import Path

from .campaign import dump
from .play import ACTIONS, COMMAND_GUIDE, INVENTORY_ITEMS, START
from .video_background import VideoSnapshot
from .video_events import VideoReader


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("question")
    args = parser.parse_args()
    with VideoSnapshot(args.path) as game:
        if not len(game):
            parser.error("No complete turns yet")
        reader = VideoReader(
            game,
            ACTIONS[:-1],
            command_guide=COMMAND_GUIDE,
            inventory_items=INVENTORY_ITEMS,
            locations=START["world"],
        )
        report = reader.ask(args.question)
        print(dump(dict(report, published=game.published, turns=len(game))))


if __name__ == "__main__":
    main()
