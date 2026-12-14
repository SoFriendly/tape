"""Read longitude strips from an equirectangular timeline, preserving labels."""

from math import isfinite

import numpy as np


def sector(frame, heading, span=90):
    """Return a full-height copy. East is positive, with 0° in the middle column.

    Round the center and width to the nearest column. No reprojection or
    interpolation is performed, including when crossing the ±180° seam.
    """
    if frame.ndim != 2 or not frame.shape[0] or frame.shape[1] != 2 * frame.shape[0]:
        raise ValueError("Expected a 2:1 panorama")
    if not isfinite(heading) or not 0 < span <= 360:
        raise ValueError("Expected a finite heading and span in (0, 360]")
    width = frame.shape[1]
    count = round(width * span / 360)
    if not count:
        raise ValueError("Span covers less than half a column")
    center = round(width * ((heading + 180) % 360) / 360)
    start = (center - count // 2) % width
    end = start + count
    if end <= width:
        return frame[:, start:end].copy()
    return np.concatenate((frame[:, start:], frame[:, : end - width]), axis=1)


def views(history, turn, headings, span=90):
    """Decode a shared turn once and return independent crops in request order."""
    frame = history.recall(turn)
    return [sector(frame, h, span) for h in headings]


def inspect_event(
    reader, event, heading, question, *, span=90, choose=None, inspect=None
):
    """Resolve a dungeon action, then inspect only its recorded grayscale sector.

    Heading is relative to the captured camera. The host supplies the camera
    alignment. The model interpretation stays separate from verified facts.
    """
    from hashlib import sha256

    from PIL import Image

    from .sightings import _event_record
    from .stream import inspect_frame

    grid = reader.game.grid
    result = _event_record(reader, grid, event, choose, True)
    if result["status"] != "ok":
        return result
    turn = result["record"]["turn"]
    crop = sector(grid.recall(turn), heading, span)
    image = Image.fromarray(crop)
    if image.height < 512:
        image = image.resize(
            (max(1, round(image.width * 512 / image.height)), 512),
            Image.Resampling.NEAREST,
        )
    answer, used = (inspect or inspect_frame)(image.convert("RGB"), question)
    return result | {
        "heading": heading,
        "span": span,
        "crop_sha256": sha256(crop).hexdigest(),
        "interpretation": answer,
        "vision_tokens": used,
    }


def main():
    import argparse

    from .campaign import dump
    from .grid_journal import GridSnapshot
    from .journal import JournalReader
    from .play import ACTIONS, COMMAND_GUIDE, INVENTORY_ITEMS

    parser = argparse.ArgumentParser(
        description="Inspect one recorded direction at a dungeon event."
    )
    parser.add_argument("path")
    parser.add_argument("event")
    parser.add_argument("heading", type=float)
    parser.add_argument("question")
    parser.add_argument("--span", type=float, default=90)
    args = parser.parse_args()
    with GridSnapshot(args.path) as game:
        reader = JournalReader(
            game,
            ACTIONS[:-1],
            command_guide=COMMAND_GUIDE,
            inventory_items=INVENTORY_ITEMS,
        )
        result = inspect_event(
            reader, args.event, args.heading, args.question, span=args.span
        )
        print(dump(result | {"decoded": game.grid.decoded_frames}))


if __name__ == "__main__":
    main()
