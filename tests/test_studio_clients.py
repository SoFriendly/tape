import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tools.studio_clients import config_path, edit, entry


class ClientSettings(TestCase):
    def test_existing_jsonc(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            path = home / "opencode.jsonc"
            original = '{"$schema":"local","mcp":{"other":{}}}'
            path.write_text(original)
            self.assertEqual(config_path(home, "opencode", "opencode.json"), path)
            server = entry("/private/run", "opencode")
            updated = edit(original, "mcp", server)
            self.assertEqual(json.loads(updated)["mcp"], {"other": {}, "tape": server})
            self.assertEqual(edit(updated, "mcp", server), updated)
            self.assertEqual(
                json.loads(edit(updated, "mcp", server, True)), json.loads(original)
            )
            with self.assertRaises(ValueError):
                edit("// comment\n" + original, "mcp", server)
            (home / "opencode.json").touch()
            with self.assertRaises(ValueError):
                config_path(home, "opencode", "opencode.json")

            path.write_text('{"$schema":"local"}')
            self.assertEqual(
                config_path(home, "opencode", "opencode.json"), home / "opencode.json"
            )

    def test_empty_settings(self):
        server = entry("/private/run", "antigravity")
        self.assertEqual(
            json.loads(edit("", "mcpServers", server)), {"mcpServers": {"tape": server}}
        )
