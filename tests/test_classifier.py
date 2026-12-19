from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import classifier
from tape.auto_recall import context
from tape.recorder import session
from tape.statements import extract


class LocalClassifierTests(TestCase):
    def test_weights_and_heads_available(self):
        self.assertTrue(classifier.available())
        self.assertLess(classifier.WEIGHTS_PATH.stat().st_size, 64 * 1024)

    def test_natural_statement_capture(self):
        hit = extract("Let's stick with Postgres for reporting.")
        self.assertIsNotNone(hit)
        subject, fields = hit
        self.assertEqual(subject, "statement.decision.reporting")
        self.assertEqual(fields["decision"], "Let's stick with Postgres for reporting.")

    def test_semantic_recall_across_paraphrases(self):
        with TemporaryDirectory() as root, session(root, "sem") as r:
            r.append("user", "I always use Postgres instead of SQLite for analytics.")
            reply = context(
                r.memory,
                "Which database should we pick for reporting?",
                len(r.memory),
            )
            self.assertIn("Postgres", reply)

    def test_observation_location_and_retraction_paraphrases(self):
        from tape.auto_attempts import is_observation
        from tape.corrections import _edit
        from tape.location_checks import target

        self.assertTrue(is_observation("The animation feels super laggy now"))
        self.assertFalse(is_observation("Could this be a regression?"))
        self.assertEqual(
            target("Power cycle the workbench", ["workbench"]),
            "statement.occupant.workbench",
        )
        choice = _edit("Forget my earlier preference about shipping updates.")
        self.assertIsNotNone(choice)
        self.assertEqual(choice.subject, "statement.preference.shipping_updates")
        self.assertIsNone(choice.value)

    def test_on_demand_search_uncommitted_version_changes(self):
        from pathlib import Path
        from tape import transcripts as tr

        with TemporaryDirectory() as root:
            db_path = Path(root) / "history.cart"
            proj = str(Path(root) / "app")
            rows = [
                tr.turn(
                    proj,
                    "claude",
                    "sess-1",
                    0,
                    1700000001,
                    "user",
                    "Bump the package to 0.3.2 and switch the retry backoff to exponential.",
                    "{}",
                ),
                tr.turn(
                    proj,
                    "claude",
                    "sess-1",
                    1,
                    1700000002,
                    "tool_call",
                    'Edit pyproject.toml: version = "0.3.2"; Edit client.py: backoff = 2 ** attempt',
                    "{}",
                ),
                tr.turn(
                    proj,
                    "claude",
                    "sess-1",
                    2,
                    1700000003,
                    "assistant",
                    "Updated version to 0.3.2 and changed retry backoff to exponential. Left uncommitted.",
                    "{}",
                ),
            ]
            with tr.connect(db_path, write=True) as db:
                tr.append(db, rows)
                res = tr.search(
                    db,
                    {"app": proj},
                    query="what changes were in version 0.3.2 that I never committed",
                    scope="app",
                )
            self.assertTrue(res["hits"])
            self.assertIn("0.3.2", res["hits"][0]["excerpt"])
            # Follow the hit with personal_seek(window=2) to inspect all surrounding edits in one call.
            with tr.connect(db_path) as db:
                around = tr.seek(
                    db,
                    {"app": proj},
                    "app",
                    page_id=res["hits"][0]["page_id"],
                    window=2,
                )
            self.assertEqual(len(around["window_before"]), 2)
            self.assertIn("backoff = 2 ** attempt", str(around["window_before"]))

    def test_find_memory_includes_transcript_leads(self):
        import json
        from pathlib import Path
        from unittest.mock import patch

        from tape import discovery_map
        from tape import transcripts as tr

        with TemporaryDirectory() as root:
            user = Path(root).resolve()
            home = user / ".local/share/tape-studio"
            home.mkdir(parents=True)
            proj = str(user / "app")
            (home / "projects.json").write_text(json.dumps({"app": proj}))
            (home / "personal.json").write_text(json.dumps({"claude": False}))
            (home / "setup.json").write_text(json.dumps({"full_history": True}))
            with patch.object(Path, "home", return_value=user):
                with tr.connect(tr.archive_path(user), write=True) as db:
                    tr.append(
                        db,
                        [
                            tr.turn(
                                proj,
                                "claude",
                                "sess-1",
                                0,
                                1700000001,
                                "assistant",
                                "Bumped version to 0.3.2 with exponential backoff (uncommitted).",
                                "{}",
                            )
                        ],
                    )
                found = discovery_map.find(
                    home,
                    query="changes in version 0.3.2",
                    include_transcripts=True,
                    agent="claude",
                )
            self.assertTrue(
                any(
                    lead["tool"] == "page_read" and "0.3.2" in lead["excerpt"]
                    for lead in found["leads"]
                )
            )

    def test_discovery_readers_fallback_without_roots_json(self):
        import json
        from pathlib import Path
        from unittest.mock import patch

        from tape import transcripts as tr

        with TemporaryDirectory() as root:
            user = Path(root).resolve()
            home = user / ".local/share/tape-studio"
            home.mkdir(parents=True)
            proj_a = str(user / "alpha")
            proj_b = str(user / "cozy-railways")
            (home / "projects.json").write_text(json.dumps({"alpha": proj_a}))
            (home / "discovery-readers.json").write_text(json.dumps(["codex"]))
            with patch.object(Path, "home", return_value=user):
                with tr.connect(tr.archive_path(user), write=True) as db:
                    tr.append(
                        db,
                        [
                            tr.turn(
                                proj_b,
                                "codex",
                                "s1",
                                0,
                                1700000001,
                                "assistant",
                                "Installed v0.1.8 on iPad mini.",
                                "{}",
                            )
                        ],
                    )
                readable = tr.read_projects(home, "codex", raw=False)
            self.assertIn("alpha", readable)
            self.assertIn("cozy-railways", readable)
            self.assertEqual(readable["cozy-railways"], proj_b)
