import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import catalog
from tape.deck import snapshot
from tape.machines import accept, packet, views
from tape.studio import ingest


class CatalogTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "GitHub"
        for path in [
            "a/.git",
            "group/b/.git",
            "group/other",
            "skip/nested/.git",
            ".secret/.git",
            "linked",
        ]:
            (self.root / path).mkdir(parents=True)
        (self.root / "linked/.git").write_text("gitdir: elsewhere")
        (self.root / "alias").symlink_to(self.root / "a")
        (self.home / "machine").write_text("Laptop")
        (self.home / "projects.json").write_text(
            json.dumps({"pin": str(self.root / "a")})
        )
        (self.home / "roots.json").write_text(
            json.dumps({"roots": [str(self.root)], "exclude": ["skip"]})
        )

    def test_registry(self):
        with patch.object(catalog, "recent", return_value=[[1, "a" * 40]]):
            self.assertEqual(
                set(catalog.refresh(self.home)), {"pin", "group", "group--b"}
            )
        other = self.home / "other"
        other.mkdir()
        (other / "pair.json").write_text(json.dumps({"peer": "Laptop"}))
        (other / "projects.json").write_text("{}")
        (other / "machine").write_text("Desktop")
        sources = views(other, "Desktop")
        data = packet(self.home, "Laptop")
        self.assertNotIn(str(self.root), json.dumps(data))
        accept(other, "Desktop", json.dumps(data).encode())
        self.assertEqual(len(snapshot(sources)["projects"]), 3)
        self.assertEqual(
            catalog.search(other, "GROUP", 1, 1)["projects"][0]["scope"], "group--b"
        )
        data["catalog"]["pin"] = [[2, "message"]]
        with self.assertRaises(ValueError):
            accept(other, "Desktop", json.dumps(data).encode())
        self.root.rename(self.home / "offline")
        catalog.refresh(self.home)
        self.assertIsNone(catalog.catalog(self.home)["group--b"])

    def test_routing(self):
        log = self.home / ".codex/sessions/test.jsonl"
        log.parent.mkdir(parents=True)

        def cwd(name):
            return {"type": "turn_context", "payload": {"cwd": str(self.root / name)}}

        def call(kind, **kw):
            return {
                "type": "response_item",
                "timestamp": "2026-12-01T00:00:00Z",
                "payload": {"type": kind, "call_id": "abc", **kw},
            }

        start = call("custom_tool_call", name="exec", input="pio run")
        end = call(
            "custom_tool_call_output",
            output=[
                {"type": "input_text", "text": "==== [FAILED] Took 20.2 seconds ===="}
            ],
        )
        rows = [
            cwd("a"),
            start,
            end,
            start,
            cwd("group/b"),
            end,
            start,
            end,
            cwd("skip"),
            start,
            end,
        ]
        log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        result = ingest(self.home, catalog.discover(self.home), self.home)
        self.assertEqual(result["added"], {"pin": 1, "group": 0, "group--b": 1})
