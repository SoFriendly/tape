"""Shared memory for your team's AI coding agents."""

import argparse
import sys
from importlib import import_module
from pathlib import Path

from . import pair
from .onboarding import configure, initialize

TOOLS = {
    "capture": ("session_reports", "Import session logs from one project"),
    "mcp": ("mcp_server", "Serve a selected archive to an agent over stdio"),
    "github": ("team", "Sync, sign and query GitHub project history"),
    "review": ("review", "Review and share selected findings"),
    "ci": ("ci", "Build and query CI evidence"),
}
ADVANCED = {
    "personal": ("peer", "Work with structured project observations"),
    "build": ("build_receipt", "Record a receipt for a local build"),
    "camera": ("camera", "Import camera recordings and frame metadata"),
    "trial": ("trials", "Run a check and remember its exit status"),
    "deck": ("deck", "Open standalone archives and project views"),
}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # Load only the selected tool. Pass through its arguments verbatim, including
    # the -- boundary for owner-supplied build and trial commands.
    advanced = argv[:1] == ["advanced"]
    args = argv[1:] if advanced else argv
    tools = ADVANCED if advanced else TOOLS
    if args and args[0] in tools:
        name = args[0]
        module = import_module("." + tools[name][0], __package__)
        run = module.command if name == "ci" else module.main
        prefix = "tape advanced" if advanced else "tape"
        return run(args[1:], prog=f"{prefix} {name}")

    parser = argparse.ArgumentParser(
        prog="tape",
        description=__doc__,
        epilog="Start with tape init, or try tape deck --demo without connecting any agents.",
    )
    commands = parser.add_subparsers(
        dest="mode", required=True, title="commands", metavar="COMMAND"
    )

    configure(
        commands.add_parser(
            "init", help="Connect local coding agents to shared project memory"
        )
    )
    deck = commands.add_parser("deck", help="Browse conversations and project history")
    deck.add_argument(
        "cart", nargs="?", help="Open a received conversation .cart for local review"
    )
    deck.add_argument("--no-browser", action="store_true")
    deck.add_argument(
        "--demo",
        action="store_true",
        help="Explore sample data without initializing a project",
    )
    pair.configure(commands)
    backup = commands.add_parser(
        "export",
        help="Back up raw local conversations to a private file",
        description="Create an unencrypted local backup. It may contain secrets. For sharing, use Deck instead.",
    )
    backup.add_argument(
        "destination", type=Path, help="New backup file, e.g. private.cart"
    )
    for name, (_, help_text) in TOOLS.items():
        commands.add_parser(name, help=help_text)
    group = commands.add_parser(
        "advanced", help="Specialized imports, checks and standalone views"
    )
    commands = group.add_subparsers(
        dest="tool", required=True, title="tools", metavar="TOOL"
    )
    for name, (_, help_text) in ADVANCED.items():
        commands.add_parser(name, help=help_text)
    checkpoint = commands.add_parser(
        "read-stream",
        help="Verify an encrypted TAPE Drive checkpoint and read signed JSON lines",
    )
    checkpoint.add_argument("archive", type=Path)
    checkpoint.add_argument("--publisher", required=True)
    checkpoint.add_argument("--stream", required=True)
    a = parser.parse_args(argv)
    if a.mode in ("pair", "sync", "unpair"):
        return pair.execute(a, parser)
    if a.mode == "advanced":
        from .drive_snapshot import read

        return read(a, parser)
    if a.mode == "export":
        from .transcripts import backup

        try:
            backup(Path.home().resolve(), a.destination)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        print("Private, unencrypted backup written. Do not publish this file.")
        return
    if a.mode == "deck":
        from .onboarding import open_deck

        return open_deck(a, parser)
    if a.mode == "init":
        return initialize(a, parser)
