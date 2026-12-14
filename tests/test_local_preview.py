import base64
import json
from http.client import HTTPConnection
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, PngImagePlugin

from tape.deck import server
from tape.local_history import browse, preview
from tape.machines import packet, views
from tape.studio import ingest


def encoded(color):
    out = BytesIO()
    meta = PngImagePlugin.PngInfo()
    meta.add_text("note", "hidden metadata")
    Image.new("RGB", (1600, 400), color).save(out, format="PNG", pnginfo=meta)
    return base64.b64encode(out.getvalue()).decode()


class LocalPreview(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / ".codex/sessions/check.jsonl"
        self.path.parent.mkdir(parents=True)
        projects = {"book": "/book", "other": "/other"}
        (self.home / "projects.json").write_text(json.dumps(projects))
        self.red = encoded("red")
        self.blue = encoded("blue")
        payloads = [
            {"type": "function_call", "name": "view_image", "call_id": "a"},
            {
                "type": "function_call_output",
                "call_id": "a",
                "output": [
                    {
                        "type": "input_image",
                        "image_url": "data:image/png;base64," + data,
                    }
                    for data in [self.red, self.red, self.blue, "YQ=="]
                ],
            },
            {
                "role": "user",
                "type": "message",
                "content": [{"type": "input_text", "text": "Looks better."}],
            },
        ]
        rows = [{"type": "session_meta", "payload": {"cwd": "/book"}}] + [
            {
                "type": "response_item",
                "payload": p,
                "timestamp": f"2026-01-01T00:00:0{i}Z",
            }
            for i, p in enumerate(payloads)
        ]
        self.raw = "".join(json.dumps(r) + "\n" for r in rows)
        self.path.write_text(self.raw)
        self.assertFalse(ingest(self.home, projects, self.home)["errors"])
        self.hit = browse(
            self.home, "book", dialogue=True, user=self.home, visual=True
        )["rows"][0]
        self.args = {
            "scope": "book",
            "key": self.hit["review_key"],
            "image": self.hit["previews"][0]["id"],
            "session": self.hit["source"]["session"],
        }

    def test_caption_attachments_are_bound_to_one_message(self):
        caption = "That made it worse."
        marker = '<image name=[Image #1] path="/private/file.png">'
        contents = [
            {"type": "input_text", "text": marker},
            {"type": "input_image", "image_url": "data:image/png;base64," + self.blue},
            {"type": "input_text", "text": "</image>"},
            {"type": "input_text", "text": caption},
        ]
        extra = {
            "type": "response_item",
            "timestamp": "2026-01-01T00:00:03Z",
            "payload": {"type": "message", "role": "user", "content": contents},
        }
        tail = {
            "type": "response_item",
            "timestamp": "2026-01-01T00:00:04Z",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "No change."}],
            },
        }
        raw = self.raw + json.dumps(extra) + "\n" + json.dumps(tail) + "\n"
        self.path.write_text(raw)
        hits = browse(self.home, "book", dialogue=True, user=self.home)["rows"]
        later, hit = hits[:2]
        self.assertEqual(hit["quote"], caption)
        self.assertEqual(hit["images"], 1)
        self.assertNotIn("private/file", json.dumps(hits))
        self.assertNotIn(self.blue, json.dumps(hits))
        ref = hit["previews"][0]
        self.assertEqual(ref["line"], 5)
        self.assertTrue(ref["attached"])
        self.assertEqual(hit["previews"][1:], later["previews"])
        args = self.args | {"key": hit["review_key"], "image": ref["id"]}
        with Image.open(BytesIO(preview(self.home, **args, user=self.home))) as img:
            self.assertEqual(img.getpixel((0, 0)), (0, 0, 255))
            self.assertNotIn("note", img.info)
        with self.assertRaises(ValueError):
            preview(self.home, **(args | {"key": later["review_key"]}), user=self.home)
        for text in [
            raw.replace(self.blue, self.red),
            raw.replace(caption, "my password is hidden"),
            raw.replace("</image>", "another caption"),
        ]:
            self.path.write_text(text)
            with self.assertRaises(ValueError):
                preview(self.home, **args, user=self.home)

    def test_claude_caption_never_becomes_tool_context(self):
        path = self.home / ".claude/projects/demo/session.jsonl"
        path.parent.mkdir(parents=True)
        blocks = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": self.red,
                },
            },
            {
                "type": "image",
                "source": {"type": "url", "url": "https://untrusted.invalid"},
            },
            {"type": "text", "text": "It looks better."},
        ]
        row = {
            "type": "user",
            "cwd": "/book",
            "timestamp": "2026-01-02T00:00:00Z",
            "message": {"role": "user", "content": blocks},
        }
        path.write_text(json.dumps(row) + "\n")
        ingest(self.home, {"book": "/book"}, self.home)
        hit = browse(self.home, "book", dialogue=True, user=self.home)["rows"][0]
        self.assertNotIn("image_context", hit)
        self.assertEqual(len(hit["previews"]), 1)
        ref = hit["previews"][0]
        self.assertNotIn(ref["id"], json.dumps(packet(self.home, "Laptop")))
        self.assertNotIn(ref["id"], (self.home / "cursor.json").read_text())
        args = {
            "scope": "book",
            "key": hit["review_key"],
            "image": ref["id"],
            "session": hit["source"]["session"],
        }
        self.assertTrue(preview(self.home, **args, user=self.home))
        path.write_text(json.dumps(row | {"isSidechain": True}) + "\n")
        with self.assertRaises(ValueError):
            preview(self.home, **args, user=self.home)

    def test_recheck(self):
        self.assertEqual(len(self.hit["previews"]), 3)
        for data in [self.red, self.blue]:
            self.assertNotIn(data, json.dumps(self.hit))
        self.assertNotIn(self.args["image"], json.dumps(packet(self.home, "Laptop")))

        def fetch(**changes):
            return preview(self.home, **(self.args | changes), user=self.home)

        with Image.open(BytesIO(fetch())) as img:
            self.assertEqual(img.size, (1280, 320))
            self.assertNotIn("note", img.info)
            self.assertEqual(img.getpixel((0, 0)), (255, 0, 0))
        for changes in [
            {"key": "a" * 64},
            {"scope": "other"},
            {"session": "b" * 64},
            {"image": self.hit["previews"][2]["id"]},
        ]:
            with self.assertRaises(ValueError):
                fetch(**changes)
        for old, new in [
            (self.red, self.blue),
            ("Looks better.", "Looks worse."),
            ("/book", "/other"),
            ("00:00:02", "00:06:02"),
        ]:
            self.path.write_text(self.raw.replace(old, new))
            with self.assertRaises(ValueError):
                fetch()
        self.path.unlink()
        with self.assertRaises(ValueError):
            fetch()

    def test_loopback(self):
        with (
            patch.object(Path, "home", return_value=self.home),
            server(views(self.home, "Laptop")) as http,
        ):
            thread = Thread(target=http.serve_forever, args=(0.01,))
            thread.start()
            try:
                for auth, extra, status in [
                    (False, {}, 403),
                    (True, {"path": "other"}, 400),
                    (True, {}, 200),
                ]:
                    conn = HTTPConnection(*http.server_address, timeout=4)
                    try:
                        conn.request(
                            "POST",
                            "/local-preview",
                            json.dumps(self.args | extra),
                            {"Authorization": "Bearer " + http.key} if auth else {},
                        )
                        res = conn.getresponse()
                        self.assertEqual(res.status, status)
                        self.assertEqual(res.getheader("Cache-Control"), "no-store")
                        payload = res.read()
                        if status == 200:
                            self.assertEqual(res.getheader("Content-Type"), "image/png")
                            self.assertNotIn(b"hidden metadata", payload)
                            self.assertTrue(payload.startswith(b"\x89PNG"))
                    finally:
                        conn.close()
            finally:
                http.shutdown()
                thread.join()
