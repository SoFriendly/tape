import asyncio
import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tape import Memory
from tape.tool_output import excerpt


class OutputTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "session.cart"
        self.output = "running\r\n" * 5000 + "FAILED 🗝 [key]\r\n" + "ok" * 4000
        with Memory(self.path) as m:
            m.record("start", {"count": 0})
            self.assertEqual(
                m.record_tool("test", {"count": 1}, self.output, success=False), 1
            )
            m.record_tool("test", {"count": 2}, "")

    def test_reopen(self):
        with Memory(self.path, read_only=True) as m:
            hit = m.lookup("test", "count", success=False)
            self.assertEqual(hit["turn"], 1)
            page = m.recall(hit["turn"])[1][0]["outcome"]
            self.assertEqual(page["bytes"], len(self.output.encode()))
            self.assertEqual(m.page_read(page["page_id"]), self.output)
            self.assertEqual(m.page_read("p_2"), "")
            self.assertRaises(ValueError, m.page_read, "p_-1")
            self.assertRaises(KeyError, m.page_read, "p_0")
            self.assertRaises(
                PermissionError, m.record_tool, "test", {"count": 3}, "secret"
            )

    def test_rollback_and_corruption(self):
        with Memory(self.path) as m:
            db = m._store.db
            with db:
                db.execute(
                    "INSERT INTO tool_outputs SELECT 3,data FROM tool_outputs WHERE turn=1"
                )
            self.assertRaises(
                sqlite3.IntegrityError, m.record_tool, "test", {"count": 3}, "duplicate"
            )
            with db:
                db.execute(
                    "UPDATE tool_outputs SET data=(SELECT data FROM tool_outputs WHERE turn=2) WHERE turn=1"
                )
        with Memory(self.path, read_only=True) as m:
            self.assertEqual(len(m), 3)
            self.assertRaises(ValueError, m.page_read, "p_1")

    def test_resume(self):
        pieces = []
        n, c = 1, 0
        while n is not None:
            result = excerpt(self.output, "lines", None, n, 527, c)
            pieces.extend(l["text"] for l in result["lines"])
            n, c = result["next_line"], result["next_char"]
        self.assertEqual("".join(pieces), self.output)
        self.assertEqual(
            excerpt("abcde", "head_tail", None, 1, 3, 0),
            {"head": "ab", "tail": "e", "omitted_chars": 2},
        )
        self.assertRaises(ValueError, excerpt, "", "grep", None, 1, 45, 0)

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "optional MCP")
    def test_mcp(self):
        from tape.mcp_server import server

        async def check():
            mcp = server(self.path)
            _, record = await mcp.call_tool("turn", {"number": 1})
            _, result = await mcp.call_tool(
                "page_read",
                {
                    "page_id": record["events"][0]["outcome"]["page_id"],
                    "mode": "grep",
                    "query": "[key]",
                },
            )
            self.assertEqual(
                result["lines"], [{"line": 5001, "text": "FAILED 🗝 [key]\r\n"}]
            )

        asyncio.run(check())
