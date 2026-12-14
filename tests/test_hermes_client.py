import os
from importlib.util import find_spec
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from tape.hermes_client import edit, settings
from tape.onboarding import detected


@skipUnless(find_spec("yaml"), "mcp extra required")
class HermesSettings(TestCase):
    def test_preserve_neighbors(self):
        import yaml

        command = "/home/project user's computer/run"
        for original in (
            "",
            "mcp_servers: {}\n",
            "mcp_servers:\n",
            "mcp_servers:\n    other:\n        command: other # note\n",
            "mcp_servers:\n    other: {command: test}\n",
        ):
            with self.subTest(original=original):
                text = "# test\n" + original + "agent: { model: test } # retained\n"
                after = edit(text, command, False)
                self.assertIn("agent: { model: test } # retained", after)
                self.assertEqual(edit(after, command, False), after)
                self.assertEqual(
                    yaml.safe_load(after)["mcp_servers"]["tape"],
                    {"command": command, "args": ["serve", "hermes"]},
                )
                removed = edit(after, command, True)
                self.assertEqual(edit(removed, command, True), removed)
                before = yaml.safe_load(text)
                self.assertEqual(
                    yaml.safe_load(removed),
                    {**before, "mcp_servers": before.get("mcp_servers") or {}},
                )

    def test_refuse_conflicting_or_invalid_settings(self):
        for source in (
            "mcp_servers: {tape: {command: elsewhere}}",
            "mcp_servers: {}\nmcp_servers: {}",
            "mcp_servers: [private-marker",
            "mcp_servers: &servers\n  other: {}\nsecond: *servers\n",
        ):
            with self.assertRaises(ValueError) as raised:
                edit(source, "/run", False)
            self.assertNotIn("private-marker", str(raised.exception))

    def test_profile(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            user = Path(tmp).resolve()
            (user / ".hermes").mkdir()
            self.assertNotIn("hermes", detected(user))
            with patch.dict(os.environ, HERMES_HOME=str(user / "personal")):
                self.assertEqual(settings(user), user / "personal/config.yaml")
            with (
                patch.dict(os.environ, HERMES_HOME=str(user.parent)),
                self.assertRaises(ValueError),
            ):
                settings(user)
