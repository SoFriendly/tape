import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tape.cli import main


class CommandTests(unittest.TestCase):
    def test_help(self):
        for command in (
            "",
            "init",
            "deck",
            "pair",
            "unpair",
            "sync",
            "capture",
            "export",
            "github sync",
            "mcp",
            "review preview",
            "ci build",
            "ci recall",
            "advanced",
            "advanced deck",
            "advanced camera",
            "advanced personal pull",
            "advanced trial",
            "advanced build",
            "advanced read-stream",
        ):
            with self.subTest(command=command), redirect_stdout(io.StringIO()) as out:
                with self.assertRaises(SystemExit) as result:
                    main([*command.split(), "--help"])
                self.assertEqual(result.exception.code, 0)
                self.assertIn(("usage: tape " + command).rstrip(), out.getvalue())

    def test_legacy_formats(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "example.cart"
            for magic in (b"TDM3", b"TCL1"):
                path.write_bytes(magic)
                with (
                    redirect_stderr(io.StringIO()) as err,
                    self.assertRaises(SystemExit) as result,
                ):
                    main(["mcp", "--archive", str(path)])
                self.assertEqual(result.exception.code, 2)
                self.assertIn("python -m tape.history export", err.getvalue())

    def test_trial_preserves_command_boundary(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(sys, "argv", ["tape"]),
        ):
            root = Path(folder)
            with patch("tape.trials.Trial") as trial, patch("tape.trials.Personal"):
                trial.return_value.run.return_value = 0
                command = [
                    "python",
                    "-c",
                    "print('example')",
                    "--help",
                    "--input",
                    "a file",
                ]
                with self.assertRaises(SystemExit) as result:
                    main(
                        [
                            "advanced",
                            "trial",
                            "--root",
                            os.fspath(root),
                            "--scope",
                            "demo",
                            "--check",
                            "c",
                            "--input",
                            "input",
                            "--",
                            *command,
                        ]
                    )
                self.assertEqual(result.exception.code, 0)
                self.assertEqual(trial.call_args.args[2], command)
