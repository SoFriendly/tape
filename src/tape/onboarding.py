"""Set up a single-owner, local-only MCP server from a trusted installation."""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

from . import hermes_client
from .client_settings import CLIENTS, config_path, edit, entry, update

SUPPORTED = (
    "codex",
    "claude-code",
    "antigravity",
    "antigravity-ide",
    "opencode",
    "grok-build",
    "hermes",
)


def _client(name):
    return "grok-build" if name == "cursor" else name


def configure(parser):
    parser.add_argument(
        "--project",
        type=Path,
        default=Path.cwd(),
        help="Exact session directory (default current directory)",
    )
    parser.add_argument(
        "--no-redact",
        action="store_true",
        help="Allow selected local client(s) to read unredacted Personal transcripts. Requires explicit --client.",
    )
    parser.add_argument("--scope", help="Distinct project or worktree label")
    parser.add_argument(
        "--client",
        action="append",
        type=_client,
        choices=SUPPORTED,
        help="Connect only selected clients. Repeat for more.",
    )
    parser.add_argument(
        "--paired",
        action="store_true",
        help="Use the existing paired installation for Hermes. No local project registration.",
    )
    parser.add_argument(
        "--full-history",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Opt in to an unencrypted backup of all supported local conversations. Disable with --no-full-history.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Skip downloading the local MiniLM model during setup",
    )
    workspace = parser.add_mutually_exclusive_group()
    workspace.add_argument(
        "--personal", dest="workspace", action="store_const", const="personal"
    )
    workspace.add_argument(
        "--team",
        dest="workspace",
        action="store_const",
        const="team",
        help="Include verified Drive projects in Deck",
    )
    parser.add_argument(
        "--no-open", action="store_true", help="Finish setup without starting Deck"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview without writing settings or reading logs",
    )
    mode.add_argument(
        "--yes",
        action="store_true",
        help="Apply the displayed local access policy without prompting",
    )
    parser.add_argument(
        "--remove",
        action="store_true",
        help="Disconnect matching MCP clients and keep local records",
    )


def detected(user):
    markers = {
        "codex": ".codex",
        "claude-code": ".claude",
        "antigravity": ".gemini/antigravity-cli",
        "antigravity-ide": ".gemini/antigravity",
        "opencode": ".local/share/opencode",
        "cursor": ".cursor",
    }
    if (user / ".gemini/antigravity-ide").is_dir():
        markers["antigravity-ide"] = ".gemini/antigravity-ide"
    return [
        _client(name)
        for name in markers
        if (user / markers[name]).is_dir() or (user / CLIENTS[name][0]).is_file()
    ]


def _safe(user, path):
    if path.resolve() != path or not path.is_relative_to(user):
        raise ValueError(f"Refusing redirected path {path}")


def _plan(user, args):
    from .owner_sync import profile
    from .personal import _identity

    if args.no_redact and (not args.client or "hermes" in args.client or args.remove):
        raise ValueError("--no-redact requires explicit private coding clients")
    if args.paired and (
        args.client != ["hermes"] or args.scope or args.project != Path.cwd()
    ):
        raise ValueError(
            "--paired requires --client hermes and uses existing project registrations"
        )
    home = user / ".local/share/tape-studio" if args.paired else profile(user)
    _safe(user, home)
    run = home / "run"
    _safe(user, home / "personal.json")
    _safe(user, home / "setup.json")
    projects = home / "projects.json"
    native = user / "Applications/TAPE.app/Contents/MacOS/TAPE"
    if home.name != "tape-studio" or run.resolve() != native:
        _safe(user, run)
    for path in (projects, home / "machine"):
        _safe(user, path)
    scopes = json.loads(projects.read_bytes()) if projects.is_file() else {}
    folder = args.project.resolve()
    label = args.scope or re.sub("[^a-zA-Z0-9_.-]+", "-", folder.name).strip("-._")[:64]
    if args.paired and not args.remove:
        if (
            not (home / "pair.json").is_file()
            or not run.is_file()
            or not os.access(run, os.X_OK)
        ):
            raise ValueError("Paired installation unavailable")
        probe = subprocess.run(
            [str(run), "--help"], capture_output=True, check=True, timeout=10
        )
        if b"serve-readonly" not in probe.stdout:
            raise ValueError(
                "Update your paired TAPE installation before connecting Hermes"
            )
    elif not args.remove and (folder != user or args.scope):
        if (
            not folder.is_dir()
            or folder == user
            or folder == Path("/")
            or home.is_relative_to(folder)
            or folder.is_relative_to(home)
            or folder.is_relative_to(user / ".tape-private")
            or (user / ".tape-private").is_relative_to(folder)
        ):
            raise ValueError(
                "Choose a project directory outside the local memory store"
            )
        _identity(label)
        if label in scopes and scopes[label] != str(folder):
            raise ValueError("Label already in use. Choose --scope for this worktree")
        if str(folder) in scopes.values() and scopes.get(label) != str(folder):
            raise ValueError("This folder already has a different scope")
        scopes[label] = str(folder)
    edits = []
    for client in dict.fromkeys(args.client or detected(user)):
        # Keep the installed server identity stable across the desktop rename.
        name = "cursor" if client == "grok-build" else client
        if name == "hermes":
            path = hermes_client.settings(user)
        else:
            file, section = CLIENTS[name]
            path = config_path(user, name, file)
        _safe(user, path)
        before = path.read_bytes() if path.exists() else b""
        if name == "hermes":
            after = hermes_client.edit(
                before.decode(),
                str(run),
                args.remove,
                paired=home.name == "tape-studio",
            ).encode()
        else:
            try:
                after = edit(
                    before.decode(), section, entry(str(run), name), args.remove
                ).encode()
            except ValueError:
                # Automatic discovery must preserve an existing paired launcher.
                paired = user / ".local/share/tape-studio/run"
                if (
                    args.client
                    or edit(before.decode(), section, entry(str(paired), name))
                    != before.decode()
                ):
                    raise
                print(f"  Keeping {client} on its existing paired TAPE connection.")
                continue
        edits.append((client, path, before, after))
        if client in ("codex", "claude-code"):
            from .attempt_hook import configure as hooks

            config = user / (
                ".codex/hooks.json" if client == "codex" else ".claude/settings.json"
            )
            _safe(user, config)
            raw = config.read_bytes() if config.exists() else b""
            edits.append(
                (
                    client + " hooks",
                    config,
                    raw,
                    hooks(raw, run, args.remove, desktop=home.name == "tape-studio"),
                )
            )

    policy = home / "personal.json"
    if not args.paired and (not args.remove or policy.exists()):
        previous = policy.read_bytes() if policy.exists() else b""
        clients = json.loads(previous or b"{}")
        for name, _, _, _ in edits:
            if name in SUPPORTED and name != "hermes":
                if args.remove:
                    clients.pop(name, None)
                else:
                    clients[name] = args.no_redact
        edits.append(
            (
                "Personal reads",
                policy,
                previous,
                json.dumps(clients, sort_keys=True).encode(),
            )
        )
        discovery = home / "discovery-readers.json"
        _safe(user, discovery)
        if not args.remove or discovery.exists():
            prev_readers = discovery.read_bytes() if discovery.exists() else b""
            readers = json.loads(prev_readers or b"[]")
            if not isinstance(readers, list):
                readers = []
            for name, _, _, _ in edits:
                if name in SUPPORTED and name != "hermes":
                    if args.remove or args.no_redact:
                        if name in readers:
                            readers.remove(name)
                    elif name not in readers:
                        readers.append(name)
            edits.append(
                (
                    "Discovery reads",
                    discovery,
                    prev_readers,
                    json.dumps(sorted(readers)).encode(),
                )
            )
    return home, scopes, edits


def initialize(args, parser):
    from . import antigravity, local_history

    user = Path.home().resolve()
    try:
        home, scopes, edits = _plan(user, args)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        parser.error(f"Cannot prepare local setup. {exc}")
    interactive = sys.stdin.isatty() and not args.yes
    workspace = None
    regular = not args.remove and not args.paired
    if regular:
        from . import deck_history
        from .transcripts import enabled

        full = enabled(home) if args.full_history is None else args.full_history
        workspace = args.workspace or deck_history.settings(home)["mode"]
        if workspace not in ("personal", "team"):
            parser.error("Invalid local setup mode")
        print("TAPE  /  Set up local memory")
        sources = {
            **local_history.LOGS,
            **antigravity.ROOTS,
            "opencode": ".local/share/opencode/opencode.db",
            "hermes": ".hermes/state.db",
        }
        print(
            "  Histories    "
            + (
                ", ".join(k for k, v in sources.items() if (user / v).exists())
                or "none yet"
            )
        )
        print(
            "  Project      "
            + (
                str(args.project.resolve())
                if args.project.resolve() != user
                else "Deck only · home directory stays private"
            )
        )
        if len(scopes) > 1:
            print(f"  {len(scopes)} registered project folders")
        print(
            "  Clients      "
            + (
                ", ".join(
                    "Grok Build Desktop" if k == "grok-build" else k
                    for k, _, _, _ in edits
                    if k in SUPPORTED
                )
                or "no new client connections · local Deck available"
            )
        )
        changed = sum(before != after for _, _, before, after in edits)
        print(f"  Settings     {changed} to update · {len(edits) - changed} unchanged")
        if (home / "pair.json").is_file():
            from .owner_sync import describe

            print("  " + describe(home))
        if args.dry_run:
            for name, path, before, after in edits:
                print(
                    f"  {name} · {'unchanged' if before == after else 'update'} · {path}"
                )
        print(
            "\nFull history is "
            + ("ON" if full else "OFF")
            + ". When enabled, all supported chats, including secrets, go into ~/.tape-private/history.cart unencrypted. Disabling keeps existing files."
        )
        print(
            "Coding clients can read registered projects across agents. Responses and Codex or Claude edit warnings may reach their model providers."
        )
        print(
            "WARNING: --no-redact allows raw reads for selected clients."
            if args.no_redact
            else "Common secrets are masked on reads. Redaction can miss secrets."
        )
        if (home / "pair.json").exists():
            print("Existing paired project evidence is available to connected clients.")
        if "hermes" in (args.client or []):
            print(
                "Hermes gateway users can access project evidence, without conversation tools."
            )
        elif (user / ".hermes").is_dir():
            print("Hermes detected. Gateway access requires --client hermes.")
        if not args.workspace and interactive and not args.dry_run:
            print("\n  1  Personal   Local project memory")
            print("  2  Team       Personal plus TAPE Drive for reviewed findings")
            if args.full_history is None:
                print("  3  Personal + full history    4  Team + full history")
                print(
                    "Options 1 and 2 keep project memory without full-history backup."
                )
            print("No option publishes messages or changes your repositories.")
            choice = input("Choose setup. Enter to cancel: ").strip().lower()
            if args.full_history is None:
                full = choice in {"3", "4"}
                choice = {"3": "1", "4": "2"}.get(choice, choice)
            workspace = {
                "1": "personal",
                "p": "personal",
                "personal": "personal",
                "2": "team",
                "t": "team",
                "team": "team",
            }.get(choice)
            if not workspace:
                print("No changes made.")
                return
        else:
            print(f"  Mode         {workspace.title()}")
        if args.no_redact and not full:
            parser.error("--no-redact requires opt-in full history")
        setup = home / "setup.json"
        edits.append(
            (
                "Deck setup",
                setup,
                setup.read_bytes() if setup.exists() else b"",
                json.dumps(
                    {
                        **deck_history.settings(home),
                        "mode": workspace,
                        "full_history": full,
                    }
                ).encode(),
            )
        )
    else:
        print(
            "Disconnect matching TAPE entries. Local records remain."
            if args.remove
            else "Connect read-only Hermes, including gateway users, to project evidence on both paired machines."
        )
        for name, path, before, after in edits:
            print(f"  {name} · {'unchanged' if before == after else 'update'} · {path}")
    if args.dry_run:
        return
    if not args.yes and (
        not interactive
        or (not regular or args.workspace)
        and input("Apply these changes? [y/N] ").lower() not in ("yes", "y")
    ):
        print("No changes made.")
        return
    os.umask(0o077)
    if not args.remove and not args.paired:
        from .studio import atomic

        probe = subprocess.run(
            [sys.executable, "-I", "-c", "import mcp, tape.onboarding"],
            cwd=user,
            check=False,
            capture_output=True,
        )
        if probe.returncode and home.name != "tape-studio":
            parser.error(
                "Install TAPE with its mcp extra into a persistent environment first"
            )
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not getattr(args, "offline", False):
            from . import classifier

            if not classifier.available():
                classifier.ensure_model()
        if home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077:
            parser.error("Local TAPE directory must be private to the current user")
        run = home / "run"
        if home.name != "tape-studio":
            launcher = (
                "#!/bin/sh\n# tape-local launcher\nexec "
                + shlex.quote(sys.executable)
                + ' -I -m tape.onboarding "$@"\n'
            ).encode()
            old = run.read_bytes() if run.exists() else b""
            if old and not old.startswith(b"#!/bin/sh\n# tape-local launcher\n"):
                parser.error("Unrecognized local launcher")
            update(run, old, launcher)
            run.chmod(0o700)
        if not (home / "machine").exists():
            update(home / "machine", b"", b"Local\n")
        atomic(home / "projects.json", scopes)
    applied = []
    try:
        for _, path, before, after in edits:
            if before == after:
                continue
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            new = not path.exists()
            update(path, before, after)
            applied.append((path, before, after, new))
    except (OSError, ValueError):
        for path, before, after, new in reversed(applied):
            if new and path.read_bytes() == after:
                path.unlink()
            else:
                update(path, after, before)
        raise
    if regular:
        print("Indexing local memory…", flush=True)
        result = refresh(home, force=True)
        print(
            "Added check reports",
            sum(result["added"].values()),
            "updated transcript turns",
            result.get("transcripts", {}).get("updated_turns", 0),
            "scan errors",
            result["errors"],
        )
    print(
        "Restart your clients."
        if args.remove
        else "Memory ready. Restart connected clients to pick up changes."
    )

    if regular:
        from . import owner_sync

        if not (home / "pair.json").is_file() and interactive and scopes:
            import socket

            from . import pair

            aliases = owner_sync.aliases(user)
            if aliases:
                print(
                    "Configured SSH hosts (availability not checked):",
                    ", ".join(aliases),
                )
            host = input(
                "Pair another computer you own? SSH alias or Enter to skip: "
            ).strip()
            if host:
                try:
                    pair._once(
                        home,
                        argparse.Namespace(
                            mode="pair",
                            scope=[
                                k
                                for k, v in scopes.items()
                                if v == str(args.project.resolve())
                            ],
                            host=host,
                            name=socket.gethostname().split(".")[0],
                            yes=False,
                        ),
                    )
                except (ValueError, KeyError, OSError, subprocess.SubprocessError):
                    print(
                        "Pairing incomplete. Check the SSH alias and matching project labels, then retry tape pair."
                    )
        if (home / "pair.json").is_file():
            print(owner_sync.describe(home))
            if interactive and full:
                answer = (
                    input(
                        "Sync conversations with this computer? [Enter keep, all, projects, off] "
                    )
                    .strip()
                    .lower()
                )
                selection = answer
                if answer == "projects":
                    print("Registered labels:", ", ".join(scopes))
                    selection = input("Project labels separated by spaces: ").split()
                if answer == "off" or (
                    answer in ("all", "projects")
                    and selection
                    and owner_sync.confirm(home, selection)
                ):
                    try:
                        owner_sync.configure(home, selection)
                    except ValueError as e:
                        parser.error(str(e))
                    print(owner_sync.describe(home))
            if not full:
                owner_sync.configure(home, "off")
        else:
            print(
                "Another computer? Run tape init there, then tape pair SSH_ALIAS here. Conversation sync requires separate consent on both."
            )

    if regular and interactive and not args.no_open:
        print("Opening TAPE Deck. Press Ctrl-C here to close it.", flush=True)
        open_deck(argparse.Namespace(no_browser=False, demo=False), parser)


def refresh(home, *, force=False):
    import fcntl

    from .studio import handle

    with (home / "scan.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = home / "capture.json"
        if force or not path.exists() or time.time() - path.stat().st_mtime >= 5:
            return handle(home, {"action": "capture"})


def open_deck(args, parser):
    from .deck import main as dashboard
    from .machines import views

    options = ["--no-browser"] if args.no_browser else []
    if getattr(args, "cart", None):
        if args.demo:
            parser.error("Open a conversation copy outside demo mode")
        options.extend(["--open-cart", str(Path(args.cart).absolute())])
    if args.demo:
        return dashboard(argv=["--demo", *options])
    from .owner_sync import profile

    home = profile(Path.home().resolve())
    if not (home / "projects.json").is_file():
        parser.error("Run tape init first")
    os.umask(0o077)
    refresh(home)
    dashboard(
        machine_views=views(home, (home / "machine").read_text().strip()),
        argv=options,
        owner_home=home,
    )


def main():
    from .studio import handle, serve

    os.umask(0o077)
    home = Path.home().resolve() / ".local/share/tape-local"
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode", choices=["serve", "worker", "exchange", "attempts", "history"]
    )
    parser.add_argument("client", nargs="?", type=_client, choices=SUPPORTED)
    args = parser.parse_args()
    if args.mode == "attempts":
        from .attempt_hook import main as hook

        return hook(home)
    if args.mode == "history":
        from .owner_sync import endpoint

        return endpoint(home)
    if args.mode == "exchange":
        from .pair import endpoint

        endpoint(home)
    elif args.mode == "serve" and args.client:
        serve(home, args.client, read_only=args.client == "hermes")
    elif args.mode == "worker":
        refresh(home)
        print(json.dumps(handle(home, json.load(sys.stdin))))
    else:
        parser.error("Expected client")


if __name__ == "__main__":
    main()
