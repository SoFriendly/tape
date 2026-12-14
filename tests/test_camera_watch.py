import json
from datetime import UTC
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import camera_watch as watch
from tape import machines, studio


class CameraWatch(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "bench"
        self.root.mkdir()
        self.projects = {"reader": "/workspace"}
        self.cfg = {"reader": {"directory": str(self.root), "workspace": "/workspace"}}
        for key, value in [
            ("projects", self.projects),
            ("camera-watch", self.cfg),
            ("pair", {"peer": "Other"}),
        ]:
            (self.home / (key + ".json")).write_text(json.dumps(value))
        self.create("sample")

    def create(self, name):
        folder = self.root / name
        folder.mkdir()
        (folder / "1.jpg").write_bytes(b"\xff\xd8test")
        (self.root / (name + ".json")).write_text(
            json.dumps(
                {
                    "ok": True,
                    "frames": {"count": 1, "t_ms": [0], "folder": name},
                    "serial": {"text": "private sentence total=45ms"},
                }
            )
        )

    def test_versions_and_privacy(self):
        self.assertEqual(watch.refresh(self.home)["projects"]["reader"]["added"], 1)
        with patch("tape.camera.inspect", side_effect=AssertionError):
            self.assertEqual(watch.poll(self.home, "reader")["cached"], 1)
        p = self.root / "sample" / "1.jpg"
        p.write_bytes(b"\xff\xd8different")
        self.assertEqual(watch.poll(self.home, "reader")["changed"], 1)
        page = watch.browse(self.home, "reader", history=True)
        self.assertEqual(page["total"], 2)
        a, b = page["rows"]
        self.assertEqual(a["slot"], b["slot"])
        self.assertEqual(a["previous"]["changed"], ["frames_sha256"])
        self.assertNotIn("previous", b)
        self.assertNotEqual(a["record"]["frames_sha256"], b["record"]["frames_sha256"])
        self.assertNotIn("private sentence", json.dumps(page))
        self.assertNotIn(a["slot"], json.dumps(machines.packet(self.home, "Host")))
        p.unlink()
        self.assertEqual(watch.poll(self.home, "reader")["unavailable"], 1)
        self.assertEqual(watch.poll(self.home, "reader")["unavailable"], 0)
        self.assertEqual(watch.browse(self.home, "reader")["rows"], [])
        p.write_bytes(b"\xff\xd8new")
        self.assertEqual(watch.poll(self.home, "reader")["changed"], 1)
        (self.root / "sample.json").unlink()
        self.assertEqual(watch.poll(self.home, "reader")["unavailable"], 1)
        self.assertEqual(watch.browse(self.home, "reader", history=True)["total"], 5)

    def test_scope_and_availability(self):
        watch.poll(self.home, "reader")
        self.root.rename(self.home / "offline")
        self.assertEqual(watch.refresh(self.home)["errors"], 1)
        page = watch.browse(self.home, "reader")
        self.assertFalse(page["online"])
        self.assertEqual(page["total"], 1)
        (self.home / "projects.json").write_text(json.dumps({"reader": "/elsewhere"}))
        self.assertRaises(ValueError, watch.browse, self.home, "reader")
        self.assertRaises(ValueError, watch.browse, self.home, "reader", False)
        self.assertEqual(watch.refresh(self.home)["errors"], 1)

    def test_capture_loop_and_pagination(self):
        for i in range(65):
            self.create(str(i))
        with (
            patch.object(studio, "ingest", return_value={}),
            patch("tape.catalog.refresh", return_value=self.projects),
        ):
            result = studio.handle(self.home, {"action": "capture"})
        self.assertEqual(result["camera"]["projects"]["reader"]["added"], 66)
        pages = [watch.browse(self.home, "reader", i) for i in (0, 20, 40, 60)]
        turns = [r["turn"] for page in pages for r in page["rows"]]
        self.assertEqual(turns, list(range(65, -1, -1)))

    def test_recording_followups(self):
        from datetime import datetime

        from tape import local_history

        self.create("second")
        aliases = {"device": {"DeskPanel": ["panel"]}, "controller": {}}
        fixture = patch.object(
            watch, "_reviewed", return_value={"aliases": aliases, "sources": {}}
        )
        fixture.start()
        self.addCleanup(fixture.stop)
        file = self.root / "sample.json"
        file.write_text(
            file.read_text().replace("private sentence", "private sentence panel")
        )
        watch.poll(self.home, "reader")
        path = self.home / ".codex/sessions/run.jsonl"
        path.parent.mkdir(parents=True)

        def write(text, delay=10, age=0, interrupt=None):
            t = (self.root / "sample.json").stat().st_mtime + age

            def row(elapsed, **data):
                return {
                    "type": "response_item",
                    "timestamp": datetime.fromtimestamp(t + elapsed, UTC).isoformat(),
                    "payload": data,
                }

            rows = [
                {"type": "session_meta", "payload": {"cwd": "/workspace"}},
                row(
                    -1,
                    type="function_call",
                    call_id="1",
                    name="exec_command",
                    arguments="private command",
                ),
                row(0, type="function_call_output", call_id="1", output=text),
            ]
            if interrupt == "hidden":
                rows.append(
                    row(
                        1,
                        type="message",
                        role="user",
                        content=[{"type": "input_text", "text": "my password is gray"}],
                    )
                )
            if interrupt == "scope":
                rows.extend(
                    {"type": "turn_context", "payload": {"cwd": cwd}}
                    for cwd in ("/other", "/workspace")
                )
            for i, quote in enumerate(("That made it worse.", "I tried again.")):
                rows.append(
                    row(
                        delay + i,
                        type="message",
                        role="user",
                        content=[{"type": "input_text", "text": quote}],
                    )
                )
            path.write_text("".join(json.dumps(r) + "\n" for r in rows))
            studio.ingest(self.home, self.projects, self.home)

        def find(query=""):
            return local_history.browse(
                self.home,
                "reader",
                query,
                user=self.home,
                dialogue=True,
                recordings=True,
            )["rows"]

        write("private output bench/sample.json bench/second")
        (hit,) = find("sample.json")
        self.assertEqual(hit["quote"], "That made it worse.")
        leads = hit["recording_leads"]
        page = local_history.review_message(
            self.home, "reader", hit["review_key"], user=self.home
        )
        self.assertEqual(page["rows"][0]["recording_leads"], leads)
        self.assertNotIn("private output", json.dumps(page))
        with patch("tape.camera_followup.RecordingIndex", side_effect=OSError):
            offline = local_history.review_message(
                self.home, "reader", hit["review_key"], user=self.home
            )
        self.assertTrue(offline["recordings_unavailable"])
        self.assertEqual(offline["rows"][0]["quote"], hit["quote"])
        self.assertNotIn("recording_leads", offline["rows"][0])
        self.assertEqual({r["name"] for r in leads}, {"sample.json", "second.json"})
        self.assertEqual({r["line"] for r in leads}, {3})
        self.assertNotIn("private", json.dumps(hit))
        self.assertNotIn("sample.json", json.dumps(machines.packet(self.home, "Host")))
        self.assertNotIn(
            "recording_leads",
            json.dumps(
                local_history.browse(self.home, "reader", dialogue=True, user=self.home)
            ),
        )
        from hashlib import sha256

        from tape import approved, paired_topics

        args = (self.home, "reader", "shadow quality", hit["review_key"])
        lead = next(r for r in leads if r["name"] == "sample.json")
        opt = {"recording_key": lead["recording_key"], "automatic": True}
        with patch.object(Path, "home", return_value=self.home):
            plain = approved.review(*args)
            self.assertNotIn("recording", plain["proposed"])
            card = approved.review(*args, **opt)
            recording = card["proposed"]["recording"]
            self.assertEqual(recording["tool_line"], 3)
            self.assertEqual(
                recording["tool_sha256"],
                sha256(path.read_bytes().splitlines(keepends=True)[2]).hexdigest(),
            )
            self.assertEqual(recording["reported_total_ms"], 45)
            self.assertIsNone(recording["tested_revision"])
            self.assertEqual(recording["serial_mentions"]["device"], ["DeskPanel"])
            with self.assertRaises(ValueError):
                from tape.camera_followup import approved_recording

                approved_recording(
                    self.home,
                    "reader",
                    hit | {"mentions": {"device": ["Other"]}},
                    opt["recording_key"],
                )
            self.assertNotIn("private", str(card))
            self.assertNotIn("sample.json", str(card))
            self.assertNotIn("second", str(card))
            for override in (
                {"file": "x"},
                {"tool_line": 4},
                {"tested_revision": "a" * 40},
                {"frames": True},
                {"frames_sha256": "bad"},
                {"serial_mentions": {"device": ["bad/path"], "controller": []}},
            ):
                with self.subTest(override=override), self.assertRaises(ValueError):
                    paired_topics._validate(
                        args[2], card["proposed"] | {"recording": recording | override}
                    )
            with self.assertRaises(ValueError):
                approved.review(*args, **opt, approval=plain["approval"])
            frame = self.root / "sample/1.jpg"
            raw = frame.read_bytes()
            frame.write_bytes(raw + b"other")
            with self.assertRaises(ValueError):
                approved.review(*args, **opt, approval=card["approval"])
            frame.write_bytes(raw)
            approved.review(*args, **opt, approval=card["approval"])
            self.assertEqual(
                approved.recall(*args[:3])["record"]["recording"], recording
            )
            (found,) = approved.recall(
                self.home, "reader", query="DeskPanel", outcome="regression"
            )["candidates"]
            self.assertEqual(found["record"]["recording"], recording)
            self.assertNotIn("DeskPanel", found["record"]["statements"][0]["quote"])
            self.assertIn(
                recording["frames_sha256"],
                approved.prompt_note(
                    self.home,
                    {
                        "hook_event_name": "UserPromptSubmit",
                        "cwd": "/workspace",
                        "prompt": "What about shadow quality?",
                    },
                ),
            )
            self.assertNotIn(
                recording["frames_sha256"], str(machines.packet(self.home, "Host"))
            )
            for suffix, expected in [
                ("on DeskPanel", True),
                ("on panel", True),
                ("on another model", False),
                ("on Controller23", False),
                ("with SDK aaccee11", False),
                ("on panel v2", False),
                ("on panel versus Tablet", False),
                ("on panel with other settings", False),
            ]:
                with self.subTest(suffix=suffix):
                    note = approved.prompt_note(
                        self.home,
                        {
                            "hook_event_name": "UserPromptSubmit",
                            "cwd": "/workspace",
                            "prompt": "What happened to shadow quality " + suffix + "?",
                        },
                    )
                    self.assertEqual(bool(note), expected)
            write("changed output bench/sample.json bench/second")
            with self.assertRaises(ValueError):
                approved.review(*args, **opt)
        for options in (
            {"delay": 301},
            {"age": 301},
            {"delay": -1},
            {"interrupt": "hidden"},
            {"interrupt": "scope"},
        ):
            write("bench/sample.json", **options)
            self.assertFalse(find())
        write("sample.json elsewhere/bench/sample.json bench/sample.json.bak")
        self.assertFalse(find())
        write("bench/sample.json")
        self.assertTrue(find())
        (self.root / "sample.json").write_text("{}")
        self.assertFalse(find())
        with self.assertRaises(ValueError):
            local_history.browse(self.home, "reader", recordings=True)

    def test_recording_label_warnings(self):
        from tape.camera_followup import conflicting_labels

        leads = [
            {"serial_mentions": {"controller": ["a"], "device": []}},
            {"serial_mentions": {"controller": ["b"], "device": ["d"]}},
        ]
        self.assertEqual(conflicting_labels({}, leads), [])
        self.assertEqual(
            conflicting_labels({"controller": ["a"], "device": ["d"]}, leads),
            ["controller"],
        )
        self.assertEqual(
            conflicting_labels({"controller": ["a", "b"], "device": ["e"]}, leads),
            ["device"],
        )
