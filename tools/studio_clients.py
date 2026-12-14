"""Studio only. Add or remove only our own local server entries, retaining adjacent config."""

import argparse
import os
import plistlib
import subprocess
from pathlib import Path

from tape.client_settings import CLIENTS, config_path, edit, entry, update

__all__ = ["CLIENTS", "config_path", "edit", "entry", "update"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    home = Path.home()
    root = home / ".local/share/tape-studio"
    run = str(root / "run")
    if not Path(run).is_file():
        raise SystemExit("Release missing")
    for name, (file, section) in CLIENTS.items():
        path = config_path(home, name, file)
        if not path.parent.is_dir():
            continue
        original = path.read_bytes() if path.exists() else b""
        changed = edit(
            original.decode(), section, entry(run, name), args.remove
        ).encode()
        update(path, original, changed)
        print(name, "changed" if changed != original else "unchanged", flush=True)
    label = "local.tape." + (root / "machine").read_text().strip().lower() + ".capture"
    plist = home / "Library/LaunchAgents" / (label + ".plist")
    domain = "gui/" + str(os.getuid())
    data = plistlib.dumps(
        {
            "Label": label,
            "ProgramArguments": [str(Path(run).resolve()), "capture"],
            "RunAtLoad": True,
            "StartInterval": 60,
            "ProcessType": "Background",
        }
    )
    if plist.exists() and plist.read_bytes() != data:
        raise ValueError("Different service exists")
    if args.remove:
        if plist.exists():
            subprocess.run(["launchctl", "bootout", domain + "/" + label], check=False)
            plist.unlink()
    else:
        update(plist, plist.read_bytes() if plist.exists() else b"", data)
        if subprocess.run(
            ["launchctl", "print", domain + "/" + label],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode:
            subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=True)


if __name__ == "__main__":
    main()
