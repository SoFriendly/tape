"""Import, inspect and query a single TDM3 or TCL1 history on a Mac."""

import argparse
import json
from contextlib import ExitStack
from pathlib import Path

from .campaign import dump
from .columns import ColumnReader, Columns
from .compact import Compact
from .recall import fields
from .workspace import TimelineReader


def schema(timeline):
    paths = set()
    for name, values in timeline.tables.items():
        for encoded in values:
            if encoded:
                paths.update(p for p, _ in fields(json.loads(encoded), "state." + name))
    keys, columns = timeline.spec
    if keys is not None:
        for name, values in zip(keys, columns, strict=True):
            for value in values:
                paths.update(p for p, _ in fields(value, "event." + name))
    else:
        for log in columns:
            for event in log:
                paths.update(p for p, _ in fields(event, "event"))
    return sorted(paths)


def is_columnar(path):
    with path.open("rb") as f:
        return f.read(4) == b"TCL1"


def ingest(source, destination, append=False, columnar=False):
    if destination.exists() and not append:
        raise FileExistsError(
            f"Already exists: {destination}. Choose another file or append."
        )
    if append:
        columnar = is_columnar(destination)
    if append and columnar:
        game = Compact()
        with Columns(destination) as archive:
            game.rows = [archive.recall(t) for t in range(archive.size)]
    else:
        game = Compact.load(destination) if append else Compact()
    before = len(game.rows)
    with source.open(encoding="utf-8") as lines:
        for number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or set(row) != {"state", "events"}:
                raise ValueError(f"Expected state and events on line {number}")
            game.record(row["state"], row["events"])
    if len(game.rows) == before:
        raise ValueError("No records found")
    if columnar:
        Columns.write(destination, game.rows)
    else:
        game.save(destination)
    return {
        "records": len(game.rows),
        "added": len(game.rows) - before,
        "bytes": destination.stat().st_size,
    }


def run(args):
    if args.command in ("import", "append"):
        print(
            dump(
                ingest(
                    args.source,
                    args.archive,
                    args.command == "append",
                    getattr(args, "columns", False),
                )
            )
        )
        return
    with ExitStack() as stack:
        if is_columnar(args.archive):
            timeline = stack.enter_context(Columns(args.archive))
        else:
            timeline = Compact.timeline(args.archive.read_bytes())
        query(args, timeline)


def query(args, timeline):
    if args.command == "show":
        state, events = timeline.recall(args.turn)
        print(dump({"turn": args.turn, "state": state, "events": events}))
    elif args.command == "export":
        for t in range(timeline.size):
            state, events = timeline.recall(t)
            print(dump({"state": state, "events": events}))
    elif args.command == "ask":
        if isinstance(timeline, Columns):
            if "event.milestone" in timeline.paths:
                reader = ColumnReader(timeline)
            else:
                reader = TimelineReader(timeline, timeline.paths)
        else:
            reader = TimelineReader(timeline, schema(timeline))
        for question in args.questions:
            response = reader.ask(question)
            print(dump(dict(question=question, **response)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("import", "append", "show", "ask", "export"):
        sub = commands.add_parser(command)
        sub.add_argument("archive", type=Path)
        if command in ("import", "append"):
            sub.add_argument("source", type=Path)
            if command == "import":
                sub.add_argument(
                    "--columns",
                    action="store_true",
                    help="independent CPU-compressed fields for point lookups",
                )
        elif command == "show":
            sub.add_argument("turn", type=int)
        elif command == "ask":
            sub.add_argument("questions", nargs="+")
    try:
        run(parser.parse_args())
    except (ValueError, IndexError, OSError, RuntimeError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main()
