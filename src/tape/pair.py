"""One owner, two initialized stores, selected projects over trusted SSH."""

import fcntl
import json
import os
import re
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import catalog, machines, owner_sync, paired_topics
from .onboarding import refresh
from .peer import encode
from .personal import _identity
from .studio import atomic

LIMIT = 16 * 1024 * 1024


def configure(commands):
    pair = commands.add_parser(
        "pair", help="Pair selected projects with another computer you control"
    )
    pair.add_argument("host", help="Existing trusted SSH host alias")
    pair.add_argument(
        "--scope",
        action="append",
        help="Registered project label. Defaults to this folder. Repeat for more.",
    )
    pair.add_argument(
        "--name",
        default=socket.gethostname().split(".")[0],
        help="Label for this machine",
    )
    pair.add_argument(
        "--yes",
        action="store_true",
        help="Confirm the displayed sharing policy noninteractively",
    )
    sync = commands.add_parser(
        "sync", help="Refresh both paired computers from the initiating machine"
    )
    sync.add_argument(
        "--watch", action="store_true", help="Repeat every minute until stopped"
    )
    opts = sync.add_mutually_exclusive_group()
    opts.add_argument(
        "--history",
        choices=["all", "off"],
        help="Set owner conversation exchange on this Mac. Enable separately on both.",
    )
    opts.add_argument(
        "--project",
        action="append",
        help="Sync history only for these registered labels. Use on both Macs.",
    )
    sync.add_argument(
        "--yes", action="store_true", help="Confirm the owner history grant"
    )
    sync.add_argument(
        "--status",
        action="store_true",
        help="Show local pairing and conversation settings",
    )
    commands.add_parser(
        "unpair", help="Stop local exchange and forget this computer's peer snapshot"
    )


@contextmanager
def locked(home):
    if (
        home.resolve() != home
        or not (home / "projects.json").is_file()
        or home.stat().st_uid != os.getuid()
        or home.stat().st_mode & 0o077
    ):
        raise ValueError("Run tape init first in a private store")
    with (home / ".pair.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _bindings(home, machine, scopes):
    projects = catalog.projects(home)
    if not scopes or not set(scopes) <= projects.keys():
        raise ValueError(
            "Register each selected scope with tape init on both computers"
        )
    return paired_topics.bindings(
        home, _identity(machine), {_identity(k): projects[k] for k in scopes}
    )


def _check(home, config, *, create=False):
    if (
        config["peer"] == config["name"]
        or _bindings(home, config["name"], config["local"]) != config["local"]
    ):
        raise ValueError(
            "Machine names must differ and registered folders must still match"
        )
    if (home / "pair.json").exists():
        if (
            machines.pairing(home) != config
            or (home / "machine").read_text().strip() != config["name"]
        ):
            raise ValueError(
                "Different pair or scope selection. Unpair both ends before changing it."
            )
    elif not create:
        raise ValueError("Run tape pair first")


def _save(home, config):
    if not (home / "pair.json").exists():
        from .client_settings import update

        machine = home / "machine"
        update(machine, machine.read_bytes(), (config["name"] + "\n").encode())
        atomic(home / "pair.json", config)


def _receive(home, config, data):
    if (
        data.get("bindings") != config["remote"]
        or not data["catalog"].keys() <= config["remote"].keys()
    ):
        raise ValueError("Unexpected peer project or folder change")
    return machines.accept(home, config["name"], encode(data))


def _packet(home, config):
    refresh(home, force=True)
    _check(home, config)
    packet = machines.packet(home, config["name"], scopes=config["local"])
    if packet["bindings"] != config["local"]:
        raise ValueError("Project registration changed")
    return packet


def respond(home, request):
    """Local launcher endpoint. SSH supplies the authenticated owner account."""
    with locked(home):
        name, peer = _identity(request["peer"]), _identity(request["name"])
        scopes = request["bindings"]
        if not isinstance(scopes, dict) or not all(
            isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
            for v in scopes.values()
        ):
            raise ValueError("Invalid project bindings")
        config = {
            "name": name,
            "peer": peer,
            "remote": scopes,
            "local": _bindings(home, name, scopes),
        }
        _check(home, config, create=request["pair"] is True)
        if "packet" not in request:
            return config["local"]
        if request["target"] != config["local"]:
            raise ValueError("Peer registration changed")
        _save(home, config)
        _receive(home, config, request["packet"])
        return _packet(home, config)


def _ssh(alias, request):
    result = subprocess.run(
        [
            "/usr/bin/ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=8",
            _identity(alias),
            'exec "$HOME/.local/share/tape-local/run" exchange',
        ],
        input=encode(request),
        capture_output=True,
        check=True,
        timeout=90,
    )
    if len(result.stdout) > LIMIT:
        raise ValueError("Peer response too large")
    return json.loads(result.stdout)


def exchange(home, name, host, scopes, *, create):
    name, host = _identity(name), _identity(host)
    if name == host:
        raise ValueError("Use --name to distinguish this computer from the SSH alias")
    local = _bindings(home, name, scopes)
    request = {"name": name, "peer": host, "bindings": local, "pair": create}
    # Check the destination before sending any reports or approved statements.
    remote = _ssh(host, request)
    if (
        not isinstance(remote, dict)
        or remote.keys() != local.keys()
        or not all(
            isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v)
            for v in remote.values()
        )
    ):
        raise ValueError("Peer returned unexpected projects")
    config = {"name": name, "peer": host, "ssh": host, "local": local, "remote": remote}
    _check(home, config, create=create)
    _save(home, config)
    data = _packet(home, config)
    if len(encode(data)) > LIMIT:
        raise ValueError("Snapshot exceeds 16 MiB")
    reply = _ssh(host, {**request, "target": remote, "packet": data})
    return _receive(home, config, reply)


def endpoint(home):
    try:
        raw = sys.stdin.buffer.read(LIMIT + 65537)
        if len(raw) > LIMIT + 65536:
            raise ValueError
        response = encode(respond(home, json.loads(raw)))
        if len(response) > LIMIT:
            raise ValueError
        sys.stdout.buffer.write(response)
    except (KeyError, ValueError, TypeError, OSError, AttributeError):
        raise SystemExit(
            "Check paired stores, scope labels and snapshot sizes"
        ) from None


def _once(home, args):
    with locked(home):
        if args.mode == "unpair":
            if not (home / "pair.json").exists():
                raise ValueError("No local pair")
            owner_sync.configure(home, "off")
            (home / "pair.json").unlink()
            (home / "peer.json").unlink(missing_ok=True)
            # Old approvals must never address a subsequent pairing.
            (home / "pair-key").unlink(missing_ok=True)
            print(
                "Local pair disconnected. Run tape unpair on the other computer to forget its cached copy."
            )
            return
        if args.mode == "sync":
            if getattr(args, "status", False):
                print(owner_sync.describe(home))
                return
            selection = getattr(args, "history", None) or getattr(args, "project", None)
            if selection:
                if (
                    selection != "off"
                    and not args.yes
                    and not owner_sync.confirm(home, selection)
                ):
                    print("No changes made.")
                    return
                owner_sync.configure(home, selection)
                print(owner_sync.describe(home))
                return
            if home.name == "tape-studio":
                if not machines.pairing(home).get("ssh"):
                    raise ValueError("Run sync on the initiating machine")
                from .studio import handle

                handle(home, {"action": "capture"})
                machines.exchange(home)
                print("Received history turns:", owner_sync.sync(home) or 0)
                return
        if args.mode == "pair":
            if home.name == "tape-studio":
                raise ValueError("Already paired. Use tape sync --status.")
            projects = catalog.projects(home)
            scopes = args.scope or [
                s for s, p in projects.items() if p == str(Path.cwd().resolve())
            ]
            if not scopes or not set(scopes) <= projects.keys():
                raise ValueError("Choose a registered folder or pass --scope LABEL")
            name, host = _identity(args.name), _identity(args.host)
            print(f"Pair {name} with SSH host {host} for {', '.join(scopes)}.")
            print(
                "Share existing and future check summaries, source IDs, recent commit IDs and dates both ways. Only separately approved topics go to the other machine. All connected agents there can read the results."
            )
            if not args.yes and (
                not sys.stdin.isatty()
                or input("Pair these trusted computers? [y/N] ").lower()
                not in ("y", "yes")
            ):
                print("No changes made.")
                return
        else:
            pair = machines.pairing(home)
            if not pair.get("ssh"):
                raise ValueError(
                    "Run tape sync from the computer that started the pair"
                )
            name, host, scopes = pair["name"], pair["ssh"], pair["local"]
        result = exchange(home, name, host, scopes, create=args.mode == "pair")
        owner_sync.sync(home)
        print(
            f"Synced {len(result)} projects with {host}. Received {sum(result.values())} check reports.",
            flush=True,
        )


def execute(args, parser):
    os.umask(0o077)
    home = owner_sync.profile(Path.home().resolve())
    watch = getattr(args, "watch", False)
    if watch and (args.status or args.history or args.project):
        parser.error("Configure history before starting the watcher")
    try:
        while True:
            try:
                _once(home, args)
            except subprocess.SubprocessError:
                error = "Exchange failed. Check trusted SSH access, matching scope labels and TAPE versions. Retry tape pair if setup was interrupted."
                if not watch:
                    parser.error(error)
                print(error, file=sys.stderr, flush=True)
            if not watch:
                return
            time.sleep(60)
    except KeyboardInterrupt:
        return
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
        parser.error(str(exc))
