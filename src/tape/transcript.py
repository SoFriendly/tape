"""Record visible console exchanges against a campaign turn without advancing it."""

import argparse
import builtins
import re
from contextlib import nullcontext
from pathlib import Path

from .campaign import dump
from .video_memory import VideoMemory

# Even JSON control escapes fit comfortably in a 1 MiB group of 64 chunks.
CHARS = 2000


def _proposal(row):
    if row["role"] == "prompt":
        match = re.fullmatch(r"Play '([^']+)'\? \[y/N\] ", row["text"])
        if match:
            return match[1]
    return None


def _events(row, i):
    if i == 0:
        return [{"action": "chat:start"}]
    action = _proposal(row)
    return [{"action": "chat:" + action}] if action else []


class Transcript:
    def __init__(self, game, log):
        self.game = game
        self.log = log
        self.identity = (
            game.stream if hasattr(game, "stream") else game.reader.stream
        ).hex()
        if len(log):
            last = log.recall(len(log) - 1)[0]
            if last.get("campaign") != self.identity or last["turn"] >= len(game):
                raise ValueError(
                    "Transcript belongs to a different campaign or later turn"
                )
            if last["part"] + 1 != last["parts"]:
                raise ValueError("Incomplete transcript message")

    def write(self, role, text):
        parts = max(1, (len(text) + CHARS - 1) // CHARS)
        for part in range(parts):
            row = {
                "campaign": self.identity,
                "turn": len(self.game) - 1,
                "role": role,
                "part": part,
                "parts": parts,
                "text": text[part * CHARS : (part + 1) * CHARS],
            }
            self.log.record(row, _events(row, len(self.log)))

    def input(self, prompt):
        self.write("prompt", prompt)
        answer = builtins.input(prompt)
        self.write("player", answer)
        return answer

    def print(self, *args):
        text = " ".join(map(str, args))
        self.write("host", text + "\n")
        builtins.print(text)


def messages(log, *, offset=0):
    """Reassemble even when a message spans independent picture groups."""
    chunks = []
    for i in range(len(log)):
        row, events = log[i]
        key = row["campaign"], row["turn"], row["role"], row["parts"]
        if not chunks:
            current = key
        if (
            (events and events != _events(row, i + offset))
            or current != key
            or row["part"] != len(chunks)
        ):
            raise ValueError("Discontinuous transcript message")
        chunks.append(row["text"])
        if len(chunks) == row["parts"]:
            yield {
                "campaign": key[0],
                "turn": key[1],
                "role": key[2],
                "text": "".join(chunks),
            }
            chunks.clear()
    if chunks:
        raise ValueError("Incomplete transcript message")


def _message(log, i):
    """Return a complete message and the chunk offsets on either side."""
    if not 0 <= i < len(log):
        return None, i, i
    row = log[i][0]
    start = i - row["part"]
    end = start + row["parts"]
    if start < 0 or end > len(log) or not start <= i < end:
        raise ValueError("Incomplete transcript message")
    parts = [log[j] for j in range(start, end)]
    (message,) = messages(parts, offset=start)
    return message, start - 1, end


def _position(log, action, which):
    directory = log.event_directory
    if directory and "*chat:start" in directory.stats:
        entry = directory.stats.get("*chat:" + action)
        return entry[1 if which == "first" else -1][0] if entry else None
    # Transcripts started before prompt indexing retain scan semantics on append.
    found = None
    for i in range(len(log)):
        if _proposal(log[i][0]) == action:
            found = i
            if which == "first":
                break
    return found


def proposal(game, log, description, *, which="first", model=None):
    """Resolve a visible Play prompt, then separately verify its game effect."""
    from .dm import qwen
    from .play import ACTIONS

    if which not in ("first", "last"):
        raise ValueError("Expected first or last")
    if log[len(log) - 1][0].get("campaign") != game.stream.hex():
        raise ValueError("Transcript belongs to a different campaign")
    action = description
    tokens = 0
    if action not in ACTIONS[:-1]:
        action, tokens = (model or qwen)(
            "Identify the single proposed dungeon action in this description. "
            "Ignore acceptance and outcome. Output only the exact action name or UNKNOWN if unclear. "
            "Actions " + dump(ACTIONS[:-1]) + "\nDescription " + dump(description)
        )
    result = {"status": "unknown", "tokens": tokens}
    if action not in ACTIONS[:-1]:
        return result
    result["action"] = action
    i = _position(log, action, which)
    if i is None:
        return result
    prompt, before, after = _message(log, i)
    turn = prompt["turn"]
    identity = game.stream.hex()

    def matches(row, role, t):
        return (
            row
            and row["campaign"] == identity
            and row["turn"] == t
            and row["role"] == role
        )

    if (
        not matches(prompt, "prompt", turn)
        or _proposal(prompt) != action
        or not 0 <= turn < len(game)
    ):
        raise ValueError("Invalid proposal reference")
    request, before, _ = _message(log, before)
    if matches(request, "host", turn) and re.fullmatch(
        r"Turn \d+ • [^\n]+\n", request["text"]
    ):
        request, _, _ = _message(log, before)
    if not matches(request, "player", turn):
        return result
    result.update(
        turn=turn, request=request["text"], inventory_before=game[turn][0]["inventory"]
    )
    reply, _, after = _message(log, after)
    if not matches(reply, "player", turn):
        return result
    result["reply"] = reply["text"]
    if reply["text"].lower() != "y":
        result.update(status="declined")
        return result
    result.update(status="accepted_unverified")
    output, _, _ = _message(log, after)
    if turn + 1 >= len(game) or not matches(output, "host", turn + 1):
        return result
    state, events = game[turn + 1]
    if len(events) != 1:
        return result
    event = events[0]
    if (
        event.get("player") == request["text"]
        and event.get("action") == action
        and type(event.get("succeeded")) is bool
        and output["text"] == event.get("outcome", "") + "\n"
    ):
        result.update(
            status="accepted",
            resolved_turn=turn + 1,
            succeeded=event["succeeded"],
            outcome=event["outcome"],
            inventory_after=state["inventory"],
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("phrase", nargs="?", default="")
    parser.add_argument("--turn", type=int)
    parser.add_argument(
        "--proposal", help="Describe a suggested action to verify against --game"
    )
    parser.add_argument("--game", type=Path)
    parser.add_argument("--which", choices=["first", "last"], default="first")
    parser.add_argument("--seal", type=Path, help="Write a new read-only HEVC archive")
    parser.add_argument(
        "--sealed", action="store_true", help="Read a sealed transcript"
    )
    parser.add_argument("--stride", type=int, choices=(64, 256, 1024))
    from .chat_blocks import WIDTHS, ChatArchive, export

    parser.add_argument(
        "--luma-bits",
        type=int,
        choices=WIDTHS,
        help="Center sealed samples in the Main10 range",
    )
    args = parser.parse_args()
    if args.luma_bits and not args.seal:
        parser.error("--luma-bits requires --seal")

    if args.stride and not args.seal:
        parser.error("--stride requires --seal")
    if args.seal:
        from .video_background import pending_logs

        if (
            args.sealed
            or args.game
            or args.proposal
            or args.phrase
            or args.turn is not None
        ):
            parser.error("Export from a live-format transcript without search options")
        if pending_logs(args.path):
            parser.error("Recover pending transcript messages before exporting")
        with VideoMemory(args.path) as log:
            export(log, args.seal, args.stride or 256, luma_bits=args.luma_bits)
        return
    if bool(args.proposal) != bool(args.game) or (
        args.game and (args.phrase or args.turn is not None)
    ):
        parser.error("Use --proposal with --game and no search filters")
    with (
        nullcontext(ChatArchive(args.path)) if args.sealed else VideoMemory(args.path)
    ) as log:
        if args.game:
            with VideoMemory(args.game) as game:
                result = proposal(game, log, args.proposal, which=args.which)
                result.update(
                    chat_pictures=log.decoded_frames, game_pictures=game.decoded_frames
                )
                print(dump(result))
            return
        for message in messages(log):
            if args.turn is not None and message["turn"] != args.turn:
                continue
            if args.phrase.casefold() in message["text"].casefold():
                print(dump(message))


if __name__ == "__main__":
    main()
