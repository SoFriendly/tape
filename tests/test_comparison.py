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
from tape.review import preview


class Comparison(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.history = Personal(self.root, "home")
        self.q = "What was the previous delivery window for order 42?"

    def write(self, stamp, value, agent="runner"):
        self.history.observe(
            "order_42",
            {"delivery_window": value, "private": "do-not-return"}
            if value is not None
            else {},
            agent=agent,
            session_id=agent,
            turn=stamp,
            timestamp=stamp,
        )

    def test_adjacent_and_late(self):
        self.write(3, "morning")
        self.assertFalse(self.history.context(self.q))
        self.write(1, "evening", "courier")
        self.write(2, "morning", "courier")
        pair = self.history.comparison(self.q)
        self.assertEqual([h["source"]["turn"] for h in pair.values()], [2, 3])
        self.assertEqual([h["value"] for h in pair.values()], ["morning", "morning"])
        self.assertEqual(
            self.history.comparison(self.q, at=2)["previous"]["value"], "evening"
        )
        self.assertNotIn("do-not-return", self.history.context(self.q))
        self.assertIsNone(self.history.evidence(self.q, at=2))
        with self.assertRaises(ValueError):
            preview(self.history, "team", [self.q])
        with patch("tape.host.project_snapshot", side_effect=AssertionError):
            self.assertEqual(
                combined_context(self.history, self.q, {}), self.history.context(self.q)
            )

    def test_ambiguity_or_gap(self):
        self.write(1, "first")
        self.write(2, None)
        self.write(3, "later")
        self.assertFalse(self.history.context(self.q))
        self.write(4, "last")
        self.assertTrue(self.history.context(self.q))
        self.write(3, "unclear", "other")
        self.assertFalse(self.history.context(self.q))
        self.write(5, "API key: secret")
        self.assertFalse(self.history.context(self.q))
        self.write(6, "again")
        self.assertFalse(self.history.context(self.q))
        self.write(7, "current")
        for extra in [
            " yesterday",
            " before dispatch",
            " for order 43",
            " and order 43",
            " previously",
            " now",
        ]:
            self.assertFalse(self.history.context(self.q[:-1] + extra + "?"))
        self.assertFalse(Personal(self.root, "different").context(self.q))

    def test_recorded_preference(self):
        q = "What did I previously prefer for shipping?"
        with Memory(self.root / "chat.cart") as memory:
            host = self.history.recorder(
                memory, agent="helper", session_id="chat", statements=True
            )
            host.on_user("I prefer mail for shipping.", timestamp=1)
            host.on_user("Actually, I prefer pickup for shipping.", timestamp=2)
            self.assertIn("prefer mail", host.on_user(q, timestamp=3))
            host.on_user("I no longer prefer pickup for shipping.", timestamp=4)
            self.assertFalse(host.on_user(q, timestamp=5))
            host.on_user("I prefer courier for shipping.", timestamp=6)
            self.assertFalse(host.on_user(q, timestamp=7))

    def test_cli(self):
        self.write(1, "first")
        self.write(2, "second")
        self.write(3, "third")
        data = subprocess.check_output(
            [
                sys.executable,
                "-I",
                "-m",
                "tape.peer",
                "compare",
                "--root",
                str(self.root),
                "--scope",
                "home",
                "--at",
                "2",
                self.q,
            ]
        )
        self.assertEqual(json.loads(data)["previous"]["value"], "first")

    @skipUnless(find_spec("mcp"), "requires MCP extra")
    def test_live_game_mcp(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def check():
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
                    "campaign",
                ],
                cwd=str(self.root),
            )
            game = Personal(self.root, "campaign")
            async with (
                stdio_client(params) as streams,
                ClientSession(*streams) as client,
            ):
                await client.initialize()

                async def query():
                    response = await client.call_tool(
                        "personal_comparison",
                        {"question": "What was the previous key count for quest 7?"},
                    )
                    self.assertFalse(response.isError)
                    return response.structuredContent["comparison"]

                for actor, stamp, count in [
                    ("gm", 1, 4),
                    ("player", 2, 3),
                    ("gm", 3, None),
                ]:
                    with Memory(self.root / f"turn{stamp}.cart") as m:
                        host = game.recorder(
                            m,
                            agent=actor,
                            session_id=str(stamp),
                            subjects={"inventory": "quest_7"},
                        )
                        host.on_tool(
                            "inventory",
                            {
                                "event": "refresh",
                                "state": {"key_count": count}
                                if count is not None
                                else {},
                            },
                            status="ok",
                            timestamp=stamp,
                        )
                    pair = await query()
                    if stamp == 2:
                        self.assertEqual(
                            [(h["value"], h["source"]["agent"]) for h in pair.values()],
                            [(4, "gm"), (3, "player")],
                        )
                    else:
                        self.assertIsNone(pair)

        asyncio.run(check())
