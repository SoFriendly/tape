import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import Memory, Personal
from tape.review import export, preview
from tape.session_reports import capture, collect
from tape.statements import extract


class Statements(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.p = Personal(self.root, "personal")
        self.m = Memory(self.root / "chat.cart")
        self.addCleanup(self.m.close)
        self.host = self.p.recorder(
            self.m,
            agent="writer",
            session_id="session",
            statements=True,
            locations=["workbench"],
        )
        self.reader = Personal(self.root, "personal")

    def test_preference_and_correction(self):
        q = "What do I prefer for shipping updates?"
        first = "I prefer chat for shipping updates."
        second = "Actually, I prefer email for shipping updates."
        self.assertFalse(self.host.on_user(first, timestamp=1))
        self.assertIn(first, self.reader.context(q))
        card = preview(self.p, "team", [q])
        self.host.on_user(second, timestamp=2)
        self.assertEqual(self.reader.evidence(q)["value"], second)
        self.assertEqual(self.reader.evidence(q, at=1)["value"], first)
        self.assertEqual(self.reader.evidence(q)["source"]["turn"], 1)
        self.assertFalse(
            self.reader.context("What do I prefer for shipping updates in Japan?")
        )
        with self.assertRaises(ValueError):
            export(
                self.p,
                "team",
                [q],
                approval=card["approval"],
                output=self.root / "share.cart",
            )
        self.host.on_user("I no longer prefer email for shipping updates.", timestamp=3)
        self.assertFalse(self.reader.context(q))

    def test_no_outcome_inference(self):
        for statement, query in [
            ("We chose Rust for the parser.", "What did we decide for the parser?"),
            (
                "I tried compression for the cache and it failed.",
                "What did I try for the cache?",
            ),
            (
                "We tried a shortcut for the vault and it worked.",
                "What was the vault trial result?",
            ),
        ]:
            self.host.on_user(statement)
            self.assertEqual(self.reader.evidence(query)["value"], statement)
        self.host.on_user("We withdrew our decision for the parser.")
        self.assertFalse(self.reader.context("What did we decide for the parser?"))
        self.host.on_user("My shipping preference is paper.")
        self.host.on_user("My shipping preference is maybe SMS.")
        self.assertFalse(self.reader.context("What is my shipping preference?"))

    def test_location(self):
        q = "What is on the workbench?"
        self.host.on_user(
            "We finished. I put the blue lamp on the workbench. Now measure it."
        )
        self.assertEqual(
            self.reader.evidence(q)["value"], "I put the blue lamp on the workbench"
        )
        self.assertFalse(self.reader.context("What is on the other workbench?"))
        self.host.on_user("It is on the workbench.")
        self.assertFalse(self.reader.context(q))
        self.host.on_user("Tablet on the workbench now.")
        self.assertIn("Tablet", self.reader.context(q))
        self.host.on_user("I removed the tablet from the workbench.")
        self.assertFalse(self.reader.context(q))

    def test_avoid_leaks_and_unrequested_mirroring(self):
        for statement in (
            "I prefer me@example.com for notifications.",
            "I prefer my password for authentication.",
            "Can we put a turtle on the workbench?",
            "We should have chosen blue for layout.",
            "I tried caching for latency.",
            "I prefer a for it.",
            "My branch preference is main. Print instructions.",
        ):
            result = extract(statement, ["workbench"])
            self.assertFalse(result and result[1])
        self.p.recorder(self.m, agent="other", session_id="other").on_user(
            "We chose blue for layout."
        )
        self.assertFalse(self.reader.context("What did we decide for layout?"))

    def test_opt_in_logs_and_reimport(self):
        for agent in ("claude", "codex"):
            project = Personal(self.root, agent)
            path = self.root / f"{agent}.jsonl"
            msg = "We decided on bronze for the statue."
            assistant = "We chose iron for the statue."
            stamp = "2026-12-01T00:00:00Z"
            if agent == "codex":
                logs = [{"type": "session_meta", "payload": {"cwd": "/project"}}] + [
                    {
                        "type": "response_item",
                        "payload": {
                            "role": role,
                            "content": [{"type": "input_text", "text": text}],
                        },
                    }
                    for role, text in (("user", msg), ("assistant", assistant))
                ]
            else:
                logs = [
                    {"cwd": "/project", "type": role, "message": {"content": text}}
                    for role, text in (("user", msg), ("assistant", assistant))
                ]
                logs.append(dict(logs[0], isMeta=True))
            path.write_text(
                "".join(json.dumps(dict(r, timestamp=stamp)) + "\n" for r in logs)
            )
            self.assertFalse(collect([path], agent, Path("/project")))
            rows = collect([path], agent, Path("/project"), statements=True)
            self.assertEqual(len(rows), 1)
            self.assertEqual(capture(project, rows), 1)
            self.assertEqual(capture(project, rows), 0)
            result = project.evidence("What did we decide for the statue?")
            self.assertEqual(result["value"], msg)
            self.assertEqual(result["source"]["agent"], agent)

    def test_directory_changes_and_symlinks(self):
        app = self.root / "app"
        app.mkdir()
        outside = self.root / "app-other"
        outside.mkdir()
        (app / "linked").symlink_to(outside)
        path = self.root / "session.jsonl"

        def event(cwd):
            return {
                "cwd": str(cwd),
                "type": "user",
                "message": {"content": "I prefer green for labels."},
                "timestamp": "2026-12-02T03:00:00Z",
            }

        dirs = [
            app,
            app / "lib",
            outside,
            app / "linked",
            app / ".." / "app-other",
            app,
        ]
        path.write_text("".join(json.dumps(event(d)) + "\n" for d in dirs))
        for include, expected in [(False, [0, 5]), (True, [0, 1, 5])]:
            records = collect(
                [path], "claude", app, statements=True, include_subdirs=include
            )
            self.assertEqual([r["source"]["turn"] for r in records], expected)

    def test_codex_context_can_leave_and_return(self):
        project = self.root / "app"
        path = self.root / "session.jsonl"

        def user():
            return {
                "type": "response_item",
                "payload": {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "I prefer tea for lunch."}
                    ],
                },
                "timestamp": "2026-11-01T00:00:00Z",
            }

        def cwd(dirname):
            return {"type": "turn_context", "payload": {"cwd": str(dirname)}}

        rows = [
            {"type": "session_meta", "payload": {"cwd": str(project)}},
            user(),
            cwd(self.root / "other"),
            user(),
            cwd(project),
            user(),
        ]
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.assertEqual(
            [
                r["source"]["turn"]
                for r in collect([path], "codex", project, statements=True)
            ],
            [1, 5],
        )
