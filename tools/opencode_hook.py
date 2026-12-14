"""Install the local TAPE adapter for the detected OpenCode major version."""

import argparse
import os
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "integrations/opencode"


def adapter(executable):
    version = subprocess.check_output(
        [executable, "--version"], text=True, timeout=8
    ).strip()
    match = re.fullmatch(r"(?:opencode )?v?([12])\.\d+\.\d+", version)
    if not match:
        raise ValueError("Unsupported OpenCode version")
    major = int(match[1])
    return major, (ROOT / "tape.js").read_bytes() + (ROOT / f"v{major}.js").read_bytes()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "opencode"
    path = config / "plugins/tape.js"
    if not config.is_dir() or not config.is_absolute() or path.is_symlink():
        raise SystemExit("Check OpenCode user config path")
    if args.remove:
        if not path.exists():
            return
        if path.read_bytes() not in [
            (ROOT / "tape.js").read_bytes() + (ROOT / f"v{i}.js").read_bytes()
            for i in (1, 2)
        ]:
            raise SystemExit("Different plugin exists")
        path.unlink()
        print("Removed OpenCode adapter")
        return
    if not os.access(home / ".local/share/tape-studio/run", os.X_OK):
        raise SystemExit("Install the TAPE launcher first")
    exe = shutil.which("opencode") or home / ".opencode/bin/opencode"
    major, data = adapter(exe)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if not path.exists():
        with path.open("xb") as out:
            out.write(data)
    if path.read_bytes() != data:
        raise SystemExit("Different plugin exists")
    print(f"OpenCode {major} adapter installed")


if __name__ == "__main__":
    main()
