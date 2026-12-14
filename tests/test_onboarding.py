import asyncio
import json
import os
import subprocess
import sys
import tomllib
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless


@skipUnless(find_spec("mcp") and os.name == "posix", "MCP on Unix required")
class Onboarding(TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.project = self.user / "example"
        self.project.mkdir()
        self.home = self.user / ".local/share/tape-local"
        self.settings = self.user / ".codex/config.toml"
        self.logs = self.user / ".codex/sessions"
        self.logs.mkdir(parents=True)
        self.settings.write_text('# keep\nmodel = "local"\n')
        self.claude = self.user / ".claude.json"
        self.claude.write_text('{"theme":"dark"}')

    def cli(self, *args, expected=0):
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "from tape.ci import main;main()",
                "init",
                *args,
            ],
            cwd=self.project,
            env={"HOME": str(self.user), "PATH": os.environ["PATH"]},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        return result.stdout

    def test_mcp(self):
        for marker in (
            ".gemini/antigravity-cli",
            ".gemini/antigravity",
            ".cursor",
            ".local/share/opencode",
        ):
            (self.user / marker).mkdir(parents=True)
        self.cli("--dry-run")
        self.assertFalse(self.home.exists())
        self.assertNotIn("tape", self.settings.read_text())

        def item(kind, **fields):
            return {
                "type": "response_item",
                "timestamp": "2026-01-01T00:00:00Z",
                "payload": {"type": kind, "call_id": "a", **fields},
            }

        rows = [
            {"type": "session_meta", "payload": {"cwd": str(self.project)}},
            item("custom_tool_call", name="exec", input="pio run --private"),
            item(
                "custom_tool_call_output",
                output=[
                    {
                        "type": "input_text",
                        "text": "private\\n==== [FAILED] Took 20.2 seconds ====",
                    }
                ],
            ),
        ]
        (self.logs / "sample.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows)
        )
        self.cli("--yes")
        self.assertIn("# keep", self.settings.read_text())
        self.assertIn("tape", tomllib.loads(self.settings.read_text())["mcp_servers"])
        config = json.loads(self.claude.read_text())["mcpServers"]["tape"]
        for path in (
            ".gemini/config/mcp_config.json",
            ".gemini/antigravity/mcp_config.json",
            ".cursor/mcp.json",
            ".config/opencode/opencode.json",
        ):
            self.assertIn('"tape"', (self.user / path).read_text())
        self.assertIn("Added check reports 0", self.cli("--yes"))

        async def call():
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client

            client = StdioServerParameters(
                command=config["command"],
                args=config["args"],
                env={"HOME": str(self.user)},
            )
            async with (
                stdio_client(client) as streams,
                ClientSession(*streams) as session,
            ):
                await session.initialize()
                result = await session.call_tool("check_history", {"scope": "example"})
                return result.structuredContent

        answer = asyncio.run(asyncio.wait_for(call(), timeout=25))
        self.assertEqual(answer["count"], 1)
        self.assertEqual(answer["newest_first"][0]["state"]["result"], "failed")
        self.assertNotIn("private", json.dumps(answer))
        self.cli("--remove", "--yes")
        self.assertNotIn("tape", self.settings.read_text())
        self.assertEqual(json.loads(self.claude.read_text())["theme"], "dark")
        self.assertTrue((self.home / "reports").exists())

    def test_fail_before_writing(self):
        self.claude.write_text('{"mcpServers":{"tape":{"command":"other"}}}')
        self.cli("--yes", expected=2)
        self.assertFalse(self.home.exists())
        self.assertNotIn("tape", self.settings.read_text())
        self.cli("--yes", "--client", "codex")
        another = self.user / "sibling" / "example"
        another.mkdir(parents=True)
        self.cli("--yes", "--client", "codex", "--project", str(another), expected=2)
        self.cli(
            "--yes", "--client", "codex", "--project", str(another), "--scope", "second"
        )
        self.assertEqual(
            set(json.loads((self.home / "projects.json").read_text())),
            {"example", "second"},
        )

    def test_paired_hermes(self):
        import yaml

        paired = self.user / ".local/share/tape-studio"
        paired.mkdir(parents=True)
        run = paired / "run"
        run.write_text("#!/bin/sh\necho serve\n")
        run.chmod(0o700)
        (paired / "pair.json").write_text('{"peer":"other"}')
        config = self.user / ".hermes/config.yaml"
        config.parent.mkdir()
        config.write_text("plugins:\n  enabled: [tape-memory]\n")
        args = ["--paired", "--client", "hermes", "--yes"]
        self.cli(*args, expected=2)
        run.write_text("#!/bin/sh\necho serve-readonly\n")
        self.cli(*args)
        settings = yaml.safe_load(config.read_text())
        self.assertEqual(
            settings["mcp_servers"]["tape"],
            {"command": str(run), "args": ["serve-readonly", "hermes"]},
        )
        self.assertEqual(settings["plugins"]["enabled"], ["tape-memory"])
        self.assertFalse(self.home.exists())
        self.assertFalse((paired / "projects.json").exists())
        self.cli(*args, "--remove")
        self.assertNotIn("tape", yaml.safe_load(config.read_text())["mcp_servers"])

    def test_grok_desktop_legacy_config(self):
        folder = self.user / ".cursor"
        folder.mkdir()
        config = folder / "mcp.json"
        original = {
            "mcpServers": {
                "other": {"command": "other"},
                "tape": {
                    "command": str(self.home / "run"),
                    "args": ["serve", "cursor"],
                },
            }
        }
        config.write_text(json.dumps(original))
        self.assertIn("Grok Build Desktop", self.cli("--dry-run"))
        self.assertIn("unchanged", self.cli("--client", "grok-build", "--yes"))
        self.assertEqual(config.read_text(), json.dumps(original))
        self.cli("--client", "cursor", "--remove", "--yes")
        self.assertEqual(
            json.loads(config.read_text()),
            {"mcpServers": {"other": {"command": "other"}}},
        )
        self.cli("--client", "cursor", "--client", "grok-build", "--yes")
        self.assertEqual(json.loads(config.read_text()), original)
        self.assertFalse((self.user / ".grok").exists())

    def test_interactive_setup(self):
        for choice, mode in [
            ("", None),
            ("1", "personal"),
            ("Team", "team"),
            ("3", "personal"),
            ("4", "team"),
        ]:
            script = """
import sys, webbrowser
sys.stdin.isatty=lambda:True
def opened(url):
    assert url.startswith('http://127.0.0.1:') and '/#' in url
    print('opened local Deck')
    raise SystemExit
webbrowser.open=opened
from tape.ci import main
main()
"""
            result = subprocess.run(
                [sys.executable, "-I", "-c", script, "init"],
                input=choice + "\n",
                env={"HOME": str(self.user), "PATH": os.environ["PATH"]},
                cwd=self.user,
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            if mode is None:
                self.assertFalse(self.home.exists())
                continue
            self.assertIn("opened local Deck", result.stdout)
            self.assertEqual(
                json.loads((self.home / "setup.json").read_bytes()),
                {"mode": mode, "full_history": choice in ("3", "4")},
            )
            self.assertEqual(json.loads((self.home / "projects.json").read_bytes()), {})
            self.assertEqual(
                (self.user / ".tape-private/history.cart").is_file(),
                choice in ("3", "4"),
            )

    def test_automatic_keeps_paired_client(self):
        from tape.client_settings import entry

        original = json.dumps(
            {
                "mcpServers": {
                    "tape": entry(
                        str(self.user / ".local/share/tape-studio/run"), "claude-code"
                    )
                }
            }
        )
        self.claude.write_text(original)
        self.assertIn("existing paired", self.cli("--yes", "--team"))
        self.assertEqual(self.claude.read_text(), original)
        self.assertNotIn(
            "claude-code", json.loads((self.home / "personal.json").read_bytes())
        )
        self.cli("--yes", "--client", "claude-code", expected=2)

    def test_full_history_requires_explicit_opt_in(self):
        log = self.logs / "unregistered.jsonl"

        def message(text):
            return (
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {"role": "user", "content": text},
                    }
                )
                + "\n"
            )

        log.write_text(message("private"))
        self.cli("--yes")
        path = self.user / ".tape-private/history.cart"
        self.assertFalse(path.exists())
        self.cli("--yes", "--full-history")
        self.assertTrue(path.exists())
        data = path.read_bytes()
        log.write_text(message("changed"))
        self.cli("--yes", "--no-full-history")
        self.cli("--yes")
        self.assertEqual(path.read_bytes(), data)
