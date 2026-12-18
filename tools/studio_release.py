"""Ship a tested local wheel to a paired host without copying a checkout or agent settings."""

import argparse
import base64
import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from tape.github import pages
from tape.inclusion import commit

REMOTE = r"""
import base64,json,os,sys,subprocess,zipfile,tempfile,hashlib
from pathlib import Path
os.umask(0o077)
home=Path.home()/".local/share/tape-studio"
home.mkdir(parents=True,exist_ok=True)
runtime=home/"runtime"
if not (runtime/"bin/python").exists():
    subprocess.run([sys.executable,"-m","venv",str(runtime)],check=True)
payload=json.load(sys.stdin)
wheel=base64.b64decode(payload["wheel"])
version=hashlib.sha256(wheel).hexdigest()
if version!=payload["digest"]:
    raise ValueError("Transport mismatch")
release=home/"releases"/version
release.parent.mkdir(exist_ok=True)
py=runtime/"bin/python"
def replace(path,content,mode):
    with tempfile.NamedTemporaryFile(dir=home,delete=False) as f:
        f.write(content)
        os.chmod(f.name,mode)
    os.replace(f.name,path)
with tempfile.TemporaryDirectory(dir=home) as tmp:
    tmp=Path(tmp)
    package=tmp/payload["name"]
    package.write_bytes(wheel)
    if not (home/"current").exists() or subprocess.run([py,"-I","-c","import fastembed"],capture_output=True).returncode!=0:
        subprocess.run([py,"-m","pip","--disable-pip-version-check","install","--only-binary=:all:",str(package)+"[team]"],check=True,stdout=subprocess.DEVNULL)
    if not release.exists():
        with zipfile.ZipFile(package) as z:
            for name in z.namelist():
                if name.startswith("tape/"):
                    z.extract(name,tmp/"code")
        (tmp/"code").rename(release)
    smoke='import sys;sys.path.insert(0,sys.argv[1]);import tape.studio,tape.deck,tape.classifier,mcp;assert tape.studio.__file__.startswith(sys.argv[1]);tape.classifier.ensure_model()'
    subprocess.run([py,"-I","-c",smoke,str(release)],check=True)
    if not (home/"projects.json").exists():
        replace(home/"projects.json",json.dumps(payload["projects"]).encode(),0o600)
    if payload.get("roots") and not (home/"roots.json").exists():
        replace(home/"roots.json",json.dumps(payload["roots"]).encode(),0o600)
    if not (home/"pair.json").exists():
        replace(home/"pair.json",json.dumps(payload["pair"]).encode(),0o600)
    if payload.get("sdk") and (not (home/"sdk.json").exists() or payload["refresh"]):
        replace(home/"sdk.json",json.dumps(payload["sdk"]).encode(),0o600)
    native=Path.home()/"Applications/TAPE.app/Contents/MacOS/TAPE"
    runner=home/"run"
    if not (runner.is_symlink() and runner.readlink()==native and native.is_file()):
        replace(runner,payload["runner"].encode(),0o700)
    replace(home/"tape-review",payload["review_runner"].encode(),0o700)
    replace(home/"machine",payload["machine"].encode(),0o600)
    shortcut=Path.home()/"Applications"/"TAPE Deck.command"
    shortcut.parent.mkdir(exist_ok=True)
    command=b'#!/bin/sh\nexec "$HOME/.local/share/tape-studio/run" deck\n'
    if not shortcut.exists() or shortcut.read_bytes()==command:
        replace(shortcut,command,0o700)
    if (home/"current").is_symlink() and (home/"current").resolve()!=release:
        (tmp/"previous").symlink_to((home/"current").resolve())
        os.replace(tmp/"previous",home/"previous")
    (tmp/"current").symlink_to(release)
    os.replace(tmp/"current",home/"current")
print(version)
"""


def launcher(module):
    if module not in ("studio", "review"):
        raise ValueError
    args = '"$root" ' if module == "studio" else ""
    return f"""#!/bin/sh
set -eu
umask 077
root="$HOME/.local/share/tape-studio"
exec "$root/runtime/bin/python" -I -c 'import sys,runpy,pathlib; sys.path.insert(0,str((pathlib.Path(sys.argv.pop(1))/"current").resolve()));runpy.run_module("tape.{module}",run_name="__main__")' "$root" {args}"$@"
"""


def projection(config):
    cache = Path(config["cache"])
    project = config["project"]
    folder = cache / project
    db = folder / "git"
    if (
        subprocess.check_output(
            ["git", "-C", db, "rev-parse", "--is-shallow-repository"], text=True
        ).strip()
        != "false"
    ):
        raise ValueError("Incomplete SDK history")
    history = subprocess.check_output(
        ["git", "--no-replace-objects", "-C", db, "rev-list", "--parents", "--all"],
        text=True,
    )
    graph = {
        sha: links for sha, *links in (line.split() for line in history.splitlines())
    }
    merges = {
        str(n): r["merge_commit_sha"]
        for n, r in pages(folder / "pulls.json").items()
        if r.get("merged_at") and commit(r.get("merge_commit_sha"))
    }
    return {
        "parents": graph,
        "merges": merges,
        "project": project,
        "path": config["path"],
        "dependency_scope": config["dependency_scope"],
        "consumer_scope": config["consumer_scope"],
        "snapshot": json.loads(Path(config["snapshot"]).read_text())["snapshot"],
    }


def verify_modules(wheel, source=Path("src/tape")):
    """Reject a stale setuptools build cache before distributing a wheel."""
    expected = {
        p.relative_to(source.parent).as_posix() for p in source.rglob("*.py")
    }
    with ZipFile(wheel) as archive:
        packaged = {name for name in archive.namelist() if name.endswith(".py")}
        if packaged != expected:
            raise SystemExit(f"Wheel module mismatch: {sorted(packaged ^ expected)}")
        for name in sorted(expected):
            if archive.read(name) != (source.parent / name).read_bytes():
                raise SystemExit(f"Stale module in wheel: {name}")


def source_hash():
    files = [Path("pyproject.toml")]
    for directory in ["src/tape", "tests"]:
        files.extend(
            p
            for p in Path(directory).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        )
    return sha256(
        b"".join(
            str(p).encode() + sha256(p.read_bytes()).digest() for p in sorted(files)
        )
    ).digest()


def main():
    import shlex

    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh-sdk", action="store_true")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path.home() / ".local/share/tape-studio/deploy.json",
    )
    parser.add_argument("--both", action="store_true")
    args = parser.parse_args()
    from tape.personal import _identity

    config = json.loads(args.config.read_text())
    alias = _identity(config["ssh"])
    local, remote = (_identity(config[k]["machine"]) for k in ("local", "remote"))
    if local == remote or args.refresh_sdk and "dependency" not in config:
        parser.error(
            "Use distinct machine names and supply dependency settings for --refresh-sdk"
        )
    before = source_hash()
    subprocess.run([sys.executable, "-m", "pytest", "-q"], check=True)
    with TemporaryDirectory() as tmp:
        subprocess.run(
            ["uv", "build", "--wheel", "--out-dir", tmp],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        (path,) = Path(tmp).glob("*.whl")
        verify_modules(path)
        raw = path.read_bytes()
        if before != source_hash():
            raise SystemExit("Source changed during tests. Rebuild before deploying.")
        payload = {
            "machine": remote,
            "pair": {"peer": local},
            "roots": config["remote"].get("discovery"),
            "projects": config["remote"].get("projects", {}),
            "wheel": base64.b64encode(raw).decode(),
            "name": path.name,
            "digest": sha256(raw).hexdigest(),
            "runner": launcher("studio"),
            "review_runner": launcher("review"),
            "refresh": args.refresh_sdk,
            "sdk": projection(config["dependency"])
            if args.refresh_sdk and "dependency" in config
            else None,
        }
        subprocess.run(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                alias,
                shlex.join(["python3.12", "-c", REMOTE]),
            ],
            input=json.dumps(payload).encode(),
            check=True,
        )

        if args.both:
            payload.update(
                machine=local,
                pair={"peer": remote, "ssh": alias},
                roots=config["local"].get("discovery"),
                projects=config["local"].get("projects", {}),
            )
            subprocess.run(
                [sys.executable, "-c", REMOTE],
                input=json.dumps(payload).encode(),
                check=True,
            )


if __name__ == "__main__":
    main()
