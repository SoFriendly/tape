import asyncio
import json
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from tape import Memory, Personal
from tape.host import combined_context


class LastChange(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.personal = Personal(self.root, "demo")
        self.q = "When did the key count for quest 7 last change?"

    def observe(self, stamp, value, agent="game"):
        self.personal.observe(
            "quest_7",
            {"key_count": value, "secret_notes": "hidden"} if value is not None else {},
            agent=agent,
            session_id=agent,
            turn=stamp,
            timestamp=stamp,
        )

    def say(self, stamp, text):
        agent = f"helper{stamp}"
        with Memory(self.root / f"{agent}.cart") as m:
            self.personal.recorder(
                m, agent=agent, session_id=agent, statements=True
            ).on_user(text, timestamp=stamp)

    def test_order_and_repeat(self):
        for stamp, value in [(4, 2), (1, 1), (3, 2), (2, 1), (5, 2)]:
            self.observe(stamp, value)
        result = self.personal.last_change(self.q)
        self.assertEqual(result["before"]["source"]["turn"], 2)
        self.assertEqual(result["after"]["source"]["turn"], 3)
        self.assertEqual(result["later_repeats"], 2)
        self.assertEqual(self.personal.last_change(self.q, at=3)["later_repeats"], 0)
        self.assertIsNone(self.personal.last_change(self.q, at=2))
        with patch("tape.host.project_snapshot", side_effect=AssertionError):
            note = combined_context(self.personal, self.q, {})
        self.assertIn("later_repeats", note)
        self.assertNotIn("hidden", note)
        self.assertIsNone(self.personal.evidence(self.q))
        self.assertIsNone(self.personal.comparison(self.q))
        self.assertIsNone(self.personal.last_change(self.q[:-1] + " in cave 2?"))
        self.assertIsNone(self.personal.last_change(self.q[:-1] + " yesterday?"))
        self.observe(6, True)
        self.observe(7, 1)
        self.assertIs(self.personal.last_change(self.q)["before"]["value"], True)

    def test_gaps_and_ties(self):
        self.observe(1, 3)
        self.observe(2, None)
        self.observe(3, 1)
        self.observe(4, 1)
        self.assertFalse(self.personal.context(self.q))
        self.observe(5, 2)
        self.assertTrue(self.personal.context(self.q))
        self.observe(4, 1, "second")
        self.assertFalse(self.personal.context(self.q))
        self.observe(6, "password hidden")
        self.assertFalse(self.personal.context(self.q))

    def test_decision_and_withdrawal(self):
        q = "What was the last change to our decision for the parser?"
        self.say(1, "We chose Python for the parser.")
        self.say(2, "Actually, we chose Rust for the parser.")
        self.say(3, "Our decision for the parser is Rust.")
        result = Personal(self.root, "demo").last_change(q)
        self.assertEqual(result["after"]["source"]["agent"], "helper2")
        self.assertEqual(result["later_repeats"], 1)
        self.say(4, "We withdrew our decision for the parser.")
        self.say(5, "We chose Ruby for the parser.")
        self.assertFalse(self.personal.context(q))
        out = subprocess.check_output(
            [
                sys.executable,
                "-I",
                "-m",
                "tape.peer",
                "last-change",
                "--root",
                str(self.root),
                "--scope",
                "demo",
                "--at",
                "3",
                q,
            ]
        )
        self.assertEqual(json.loads(out), result)

    @skipUnless(find_spec("mcp"), "requires MCP")
    def test_fresh_mcp(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self.say(1, "I prefer chat for delivery updates.")
        self.say(2, "Actually, I prefer email for delivery updates.")
        self.say(3, "I still prefer email for delivery updates.")

        async def fetch():
            params = StdioServerParameters(
                command=sys.executable,
                args=[
                    "-I",
                    "-m",
                    "tape.peer",
                    "serve",
                    "--root",
                    str(self.root),
                    "--scope",
                    "demo",
                ],
            )
            async with stdio_client(params) as streams, ClientSession(*streams) as c:
                await c.initialize()
                reply = await c.call_tool(
                    "personal_last_change",
                    {
                        "question": "When did my preference for delivery updates last change?"
                    },
                )
                return reply.structuredContent["change"]

        result = asyncio.run(fetch())
        self.assertEqual(result["before"]["source"]["agent"], "helper1")
        self.assertEqual(result["after"]["source"]["agent"], "helper2")
        self.assertEqual(result["later_repeats"], 1)
