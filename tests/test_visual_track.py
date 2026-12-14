import asyncio
import base64
import importlib.util
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path

from PIL import Image

from tape import Memory, VisualTrack
from tape.live import VIEW, LossyPictureError


class VisualTrackTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.archive = Path(temp.name) / "session.cart"
        self.sidecar = self.archive.with_suffix(".visual.db")
        self.frames = [
            Image.new("RGB", VIEW, color) for color in ("red", "green", "blue")
        ]
        self.record(self.archive, "test")
        self.track = VisualTrack(self.archive, self.sidecar)

    def record(self, path, action):
        with Memory(path) as memory:
            memory.record_many([(action, {"index": i}, None, True) for i in range(3)])

    def test_random_access(self):
        self.track.write(self.frames, codec="xor", batch_size=2)
        before = self.sidecar.read_bytes()
        for i in (2, 0, 1):
            self.assertEqual(
                self.track.picture(i, require_lossless=True), self.frames[i]
            )
        self.assertRaises(IndexError, self.track.picture, -1)
        self.assertRaises(IndexError, self.track.picture, 3)
        self.assertRaises(ValueError, self.track.picture, 1, box=[0, 0, 1000, 50])
        self.assertEqual(before, self.sidecar.read_bytes())
        self.assertRaises(FileExistsError, self.track.write, self.frames)

    def test_partial(self):
        for frames in (self.frames[:-1], self.frames * 2):
            self.assertRaises(
                ValueError, self.track.write, frames, codec="rgb", batch_size=2
            )
            self.assertFalse(self.sidecar.exists())

    def test_wrong_history(self):
        self.track.write(self.frames, codec="rgb")
        other = self.archive.with_name("other.cart")
        self.record(other, "edit")
        self.assertRaises(ValueError, VisualTrack(other, self.sidecar).picture, 0)
        self.record(self.archive, "test")
        self.assertRaises(ValueError, self.track.picture, 0)

    def test_corrupt(self):
        self.track.write(self.frames, codec="rgb")
        with closing(sqlite3.connect(self.sidecar)) as db:
            with db:
                db.execute("UPDATE pictures SET position=1 WHERE id=1")
            self.assertRaises(ValueError, self.track.picture, 0)
            with db:
                db.execute("UPDATE clips SET data=zeroblob(length(data))")
            self.assertRaises(RuntimeError, self.track.picture, 1)

    @unittest.skipUnless(sys.platform == "darwin", "VideoToolbox")
    def test_exact_region(self):
        bounds = (12, 8, 88, 77)
        self.track.write(self.frames, exact_box=bounds)
        self.assertEqual(
            self.track.picture(1, box=bounds, require_lossless=True),
            self.frames[1].crop(bounds),
        )
        self.assertRaises(
            LossyPictureError, self.track.picture, 1, require_lossless=True
        )
        self.assertEqual(
            self.track.picture(1).crop(bounds), self.frames[1].crop(bounds)
        )

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "optional MCP")
    def test_stdio(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self.track.write(self.frames, codec="rgb")

        async def check(args):
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "tape.mcp_server", "--archive", str(self.archive), *args],
            )
            async with (
                stdio_client(params) as streams,
                ClientSession(*streams) as client,
            ):
                await client.initialize()
                self.assertEqual(
                    "picture" in [t.name for t in (await client.list_tools()).tools],
                    bool(args),
                )
                if args:
                    box = [12, 8, 88, 77]
                    result = await client.call_tool(
                        "picture", {"turn": 2, "box": box, "require_lossless": True}
                    )
                    self.assertFalse(result.isError)
                    png = result.content[0]
                    self.assertEqual(png.mimeType, "image/png")
                    self.assertEqual(
                        Image.open(BytesIO(base64.b64decode(png.data))).convert("RGB"),
                        self.frames[2].crop(box),
                    )

        asyncio.run(check([]))
        asyncio.run(check(["--visual", str(self.sidecar)]))

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "optional MCP")
    def test_relative_screen(self):
        import json

        from mcp.server.fastmcp.exceptions import ToolError

        from tape.bell_pages import BellPages
        from tape.mcp_server import server
        from tape.play import START, play

        async def check(mcp, args, anchor):
            blocks = await mcp.call_tool("picture_at", {**args, "offset": -1})
            self.assertEqual(
                json.loads(blocks[0].text), {"anchor": anchor, "turn": anchor - 1}
            )
            frame = Image.open(BytesIO(base64.b64decode(blocks[1].data))).convert("RGB")
            self.assertEqual(frame, self.frames[anchor - 1])
            for bad in ({"occurrence": 0}, {"occurrence": 42}, {"offset": -42}):
                with self.assertRaises(ToolError):
                    await mcp.call_tool("picture_at", {**args, **bad})

        self.track.write(self.frames, codec="rgb")
        asyncio.run(
            check(
                server(self.archive, visual=self.sidecar),
                {"action": "test", "occurrence": 2},
                1,
            )
        )
        game_file = self.archive.with_name("bell.cart")
        path = game_file.with_suffix(".db")
        with BellPages(game_file, codec="seek") as game:
            game.record(START, [])
            for action in ("take key", "drop key"):
                play(game, action, action)
        VisualTrack(game_file, path).write(self.frames, codec="rgb")
        asyncio.run(
            check(
                server(game_file, bell=True, visual=path),
                {"action": "drop key", "occurrence": "last", "success": True},
                2,
            )
        )
