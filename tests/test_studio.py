import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape.studio import handle, ingest


class Studio(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "pair.json").write_text(json.dumps({"peer": "Atlas"}))
        self.projects = {
            "example-sdk": "/work/sdk",
            "example-reader": "/work/reader",
        }
        (self.root / "projects.json").write_text(json.dumps(self.projects))
        self.query = {
            "scope": "example-sdk",
            "action": "history",
            "limit": 3,
            "runner": "all",
            "before": None,
        }

    def test_isolated_report(self):
        handle(
            self.root,
            {
                "action": "report",
                "scope": "example-sdk",
                "agent": "agy",
                "result": "passed",
                "runner": "pytest",
            },
        )
        rows = handle(self.root, self.query)
        (row,) = rows["newest_first"]
        self.assertEqual(row["source"]["agent"], "agy")
        self.assertTrue(row["state"]["self_reported"])
        self.assertFalse(
            handle(self.root, self.query | {"before": row["source"]["timestamp"]})[
                "count"
            ]
        )
        self.assertFalse(
            handle(self.root, self.query | {"scope": "example-reader"})["count"]
        )
        with self.assertRaises(ValueError):
            handle(self.root, self.query | {"scope": "../outside"})

    def test_opencode_capture(self):
        folder = self.root / ".local/share/opencode"
        folder.mkdir(parents=True)
        db = sqlite3.connect(folder / "opencode.db")
        db.executescript(
            "CREATE TABLE session(id,directory,parent_id); CREATE TABLE part(id,session_id,time_updated,data);"
        )
        for i, (cwd, parent) in enumerate(
            [("/work/sdk", None), ("/work/other", None), ("/work/sdk", "sub")]
        ):
            db.execute("INSERT INTO session VALUES(?,?,?)", (i, cwd, parent))
            data = {
                "tool": "bash",
                "state": {
                    "status": "completed",
                    "input": {"command": "pytest -q"},
                    "output": "private\n8 passed in 1.1s",
                },
            }
            db.execute(
                "INSERT INTO part VALUES(?,?,?,?)", (i, i, 2000, json.dumps(data))
            )
        db.commit()
        db.close()
        first = ingest(self.root, self.projects, self.root)
        self.assertEqual(first["added"], {"example-sdk": 1, "example-reader": 0})
        self.assertEqual(first["errors"], 0)
        self.assertEqual(
            ingest(self.root, self.projects, self.root)["added"]["example-sdk"], 0
        )
        rows = handle(self.root, self.query)
        self.assertNotIn("private", json.dumps(rows))
        self.assertEqual(rows["newest_first"][0]["state"]["passed"], 8)

    def test_two_machine_summary_boundary(self):
        from tape.deck import snapshot
        from tape.machines import accept, packet, views
        from tape.personal import Personal

        other = self.root / "other"
        other.mkdir()
        (other / "pair.json").write_text(json.dumps({"peer": "Studio"}))
        (other / "projects.json").write_text(json.dumps(self.projects))
        handle(
            self.root,
            {
                "action": "report",
                "scope": "example-sdk",
                "agent": "antigravity",
                "result": "failed",
                "runner": "unittest",
            },
        )
        payload = packet(self.root, "Studio")
        accept(other, "Atlas", json.dumps(payload).encode())
        self.assertEqual(
            handle(other, self.query)["newest_first"][0]["machine"], "Studio"
        )
        data = snapshot(views(other, "Atlas"))
        self.assertEqual(data["events"][0]["scope"], "Studio / example-sdk")
        self.assertFalse(packet(other, "Atlas")["reports"]["example-sdk"])
        with self.assertRaises(ValueError):
            accept(other, "Studio", json.dumps(payload).encode())
        Personal(self.root / "reports", "example-sdk").observe(
            "pytest",
            {"result": "failed", "quote": "never share"},
            agent="codex",
            session_id="a",
            turn=1,
            timestamp=2,
        )
        with self.assertRaises(ValueError):
            packet(self.root, "Studio")

    def test_remote_only_is_read_only(self):
        from tape.machines import accept, packet

        atlas = self.root / "atlas"
        atlas.mkdir()
        (atlas / "projects.json").write_text(json.dumps({"frontier": "/work/frontier"}))
        row = {
            "action": "report",
            "scope": "frontier",
            "agent": "codex",
            "result": "passed",
            "runner": "pytest",
        }
        handle(atlas, row)
        accept(self.root, "Studio", json.dumps(packet(atlas, "Atlas")).encode())
        result = handle(self.root, self.query | {"scope": "frontier"})
        self.assertEqual(result["newest_first"][0]["machine"], "Atlas")
        with self.assertRaises(ValueError):
            handle(self.root, row)

    def test_peer_freshness_uses_collector_not_transfer(self):
        from tape.deck import snapshot
        from tape.machines import accept, packet, views

        other = self.root / "other"
        other.mkdir()
        (other / "pair.json").write_text(json.dumps({"peer": "Studio"}))
        (other / "projects.json").write_text(json.dumps(self.projects))
        (self.root / "capture.json").write_text(
            json.dumps({"updated": 10, "errors": 2, "extra": "private"})
        )
        data = packet(self.root, "Studio")
        self.assertNotIn("private", json.dumps(data))
        accept(other, "Atlas", json.dumps(data).encode())
        result = handle(other, self.query)
        self.assertGreater(result["peer_snapshot"], 10)
        self.assertEqual(result["peer_capture"], {"updated": 10, "errors": 2})
        self.assertEqual(
            snapshot(views(other, "Atlas"))["machines"]["Studio"],
            result["peer_capture"],
        )

    def test_check_discovery_pages_and_cutoff(self):
        from unittest.mock import patch

        from tape.discovery_map import find
        from tape.machines import accept, packet

        other = self.root / "other"
        other.mkdir()
        (other / "projects.json").write_text("{}")
        (other / "pair.json").write_text(json.dumps({"peer": "Studio"}))
        (other / "machine").write_text("Atlas")
        with patch("tape.studio.time.time", return_value=1767225600):
            for scope in self.projects:
                handle(
                    self.root,
                    {
                        "action": "report",
                        "scope": scope,
                        "runner": "pytest",
                        "agent": "sample",
                        "result": "passed",
                    },
                )
        accept(other, "Atlas", json.dumps(packet(self.root, "Studio")).encode())
        data = find(other, "pytest as of 2026-01-01T00:00:00Z", limit=1)
        self.assertEqual(data["total"], 2)
        (lead,) = data["leads"]
        self.assertEqual(lead["reports_by_machine"], {"Studio": 1})
        self.assertNotIn("sample", str(data))
        self.assertNotIn("/work", str(data))
        self.assertEqual(
            handle(other, {"action": "history", "limit": 1, **lead["arguments"]})[
                "count"
            ],
            1,
        )
        self.assertNotEqual(data["leads"], find(other, offset=1)["leads"])
        self.assertFalse(find(other, "pytest", as_of="2025-12-31")["leads"])
        self.assertFalse(find(other, "unittest")["leads"])
        for options in (
            {"offset": -1},
            {"limit": False},
            {"scope": "missing"},
            {"query": " "},
            {"query": "test as of 2025-01-01", "as_of": "2026-01-01"},
        ):
            with self.assertRaises(ValueError):
                find(other, **options)
