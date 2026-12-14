"""Run an owner-configured check, remembering exit codes across independent workspaces."""

import argparse
import json
import sqlite3
import stat
import subprocess
import sys
import time
import uuid
from hashlib import file_digest, sha256
from pathlib import Path

from .peer import identity, item
from .personal import Personal, _identity
from .recorder import session


def digest(value):
    return sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def fingerprint(folder, files):
    rows = []
    for name in sorted(set(files)):
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError("Use project-relative file names")
        target = folder / path
        if target.resolve() != target or not target.is_file():
            raise ValueError("Expected a regular file without symlinks")
        with target.open("rb") as src:
            rows.append(
                [
                    str(path),
                    stat.S_IMODE(target.stat().st_mode),
                    file_digest(src, "sha256").hexdigest(),
                ]
            )
    if not rows:
        raise ValueError("Declare at least one input")
    return digest(rows)


class Trial:
    """The host binds each scope and check name to a specific procedure."""

    def __init__(self, personal, check, command, files, folder):
        self.personal = personal
        self.folder = Path(folder).resolve()
        self.files = tuple(files)
        self.command = tuple(command)
        if not self.command:
            raise ValueError("Expected a command")
        self.subject = "trial." + digest([_identity(check), self.command])[:56]

    def prior_failure(self):
        """Require agreement of all matching completed observations. Never skip a run."""
        inputs = fingerprint(self.folder, self.files)
        return self._prior(inputs)

    def _prior(self, inputs):
        latest = None
        with session(self.personal.root, self.personal.timeline) as recorder:
            memory = recorder.memory
            for index in range(len(memory)):
                if memory[index][0]["tool"] != self.subject:
                    continue
                row = item(memory, index)
                identity(row)
                state = row["state"]
                if state.get("inputs") != inputs:
                    continue
                code = state.get("exit_code")
                if (
                    set(state) != {"inputs", "exit_code"}
                    or type(code) is not int
                    or code <= 0
                    or row["source"]["agent"] != "trial"
                ):
                    return None
                if (
                    latest is None
                    or row["source"]["timestamp"] > latest["source"]["timestamp"]
                ):
                    latest = row
        return latest

    def run(self, notify):
        inputs = fingerprint(self.folder, self.files)
        try:
            prior = self._prior(inputs)
        except (OSError, ValueError, sqlite3.Error):
            prior = None
            print("TAPE history unavailable.", file=sys.stderr)
        if prior:
            notify(prior)
        code = subprocess.run(self.command, cwd=self.folder, check=False).returncode
        if code < 0:
            return code
        try:
            if fingerprint(self.folder, self.files) != inputs:
                return code
            self.personal.observe(
                self.subject,
                {"inputs": inputs, "exit_code": code},
                agent="trial",
                session_id=uuid.uuid4().hex,
                turn=0,
                timestamp=time.time(),
            )
        except (OSError, ValueError, sqlite3.Error):
            print("TAPE could not record this check.", file=sys.stderr)
        return code


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--scope", required=True)
    parser.add_argument("--check", required=True)
    parser.add_argument("--input", action="append", required=True)
    parser.add_argument(
        "--lookup", action="store_true", help="Only look for previous failures"
    )
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.command[:1] != ["--"] or len(args.command) < 2:
        parser.error("Use -- followed by the command and its arguments")
    if args.root.resolve().is_relative_to(Path.cwd().resolve()):
        parser.error("Select a private storage directory outside the working directory")
    trial = Trial(
        Personal(args.root, args.scope),
        args.check,
        args.command[1:],
        args.input,
        Path.cwd(),
    )
    if args.lookup:
        print(json.dumps(trial.prior_failure()))
        return

    def notify(prior):
        print(
            "TAPE observed a nonzero exit for this command and declared files. Other inputs or environments may differ. "
            + json.dumps(prior, separators=(",", ":")),
            file=sys.stderr,
            flush=True,
        )

    code = trial.run(notify)
    raise SystemExit(128 - code if code < 0 else code)


def prior_failures(candidates):
    """Preflight a host-owned queue without executing or reordering any candidate."""
    if not 1 <= len(candidates) <= 32:
        raise ValueError("Choose 1 to 32 named candidates")
    notes = {}
    for label, trial in candidates.items():
        _identity(label)
        hit = trial.prior_failure()
        if hit:
            notes[label] = hit
    return notes


def trial_order(candidates):
    """Return an advisory stable order plus reasons. No execution or automatic skips."""
    notes = prior_failures(candidates)
    return sorted(candidates, key=notes.__contains__), notes


if __name__ == "__main__":
    main()
