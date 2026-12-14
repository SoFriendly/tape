import json
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tools.antigravity_hook import KEY, install, request


class Hook(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="home with spaces ")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config = self.home / ".gemini/config/hooks.json"
        self.config.parent.mkdir(parents=True)
        self.config.write_text('{"existing":{"enabled":false}}')
        self.root = self.home / ".local/share/tape-studio"
        python = self.root / "runtime/bin/python"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        run = self.root / "run"
        run.write_text("""#!/bin/sh
cat >/dev/null
echo '{"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","additionalContext":"private example"}}'
""")
        run.chmod(0o700)
        self.event = {
            "hookEventName": "PreInvocation",
            "conversationId": "one",
            "rootConversationId": "one",
            "invocationNum": 0,
            "cwd": "/work",
            "workspacePaths": ["/work"],
            "lastUserInput": "question",
        }
        install(self.home, False)
        self.cmd = shlex.split(
            json.loads(self.config.read_text())[KEY]["PreInvocation"][0]["command"]
        )

    def invoke(self, **updates):
        return json.loads(
            subprocess.check_output(
                self.cmd, input=json.dumps({**self.event, **updates}).encode()
            )
        )

    def test_delivery(self):
        first = self.invoke()["injectSteps"]
        self.assertNotIn("private example", str(first[0]))
        self.assertIn("private example", first[1]["userMessage"])
        self.assertEqual(self.invoke(), {})
        self.assertTrue(self.invoke(conversationId="two", rootConversationId="two"))
        data = (self.root / "antigravity-delivery.sqlite").read_bytes()
        self.assertNotIn(b"private example", data)
        self.assertNotIn(b"question", data)

    def test_silence(self):
        for k, v in [
            ("invocationNum", 1),
            ("invocationNum", False),
            ("rootConversationId", "other"),
            ("workspacePaths", ["/work", "/other"]),
            ("workspacePaths", ["/other"]),
            ("hookEventName", "Stop"),
            ("lastUserInput", None),
        ]:
            self.assertIsNone(request({**self.event, k: v}))
        (self.root / "run").unlink()
        self.assertEqual(self.invoke(), {})

    def test_preserve(self):
        install(self.home, False)
        install(self.home, True)
        self.assertEqual(
            json.loads(self.config.read_bytes()), {"existing": {"enabled": False}}
        )
        self.config.write_text(json.dumps({KEY: {"enabled": False}}))
        with self.assertRaises(ValueError):
            install(self.home, False)
