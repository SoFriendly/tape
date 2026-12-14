import json
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from tape import drive_projects as drive
from tape.review import archive_bytes
from tape.revisions import release
from tape.studio import handle


@skipUnless(find_spec("cryptography"), "team extra required")
class Checkout(TestCase):
    def setUp(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.home = root / "local"
        self.repo = root / "work"
        self.home.mkdir()
        self.path = self.repo / ".tape/findings.json"
        self.path.parent.mkdir(parents=True)
        self.projects = self.home / "projects.json"
        self.projects.write_text(json.dumps({"game": str(self.repo)}))
        self.key = Ed25519PrivateKey.generate()
        self.config = {
            "audience": "example/game",
            "publisher": self.key.public_key().public_bytes_raw().hex(),
            "minimum": 1,
        }
        self.event = {
            "hook_event_name": "UserPromptSubmit",
            "cwd": str(self.repo),
            "prompt": "What is the left gate status?",
        }
        mock = patch("tape.team.urlopen")
        self.get = mock.start()
        self.addCleanup(mock.stop)
        self.issue(1, "locked")

    def issue(self, n, value, count=1):
        archive = self.home / "artifact"
        row = {
            "format": "reviewed-v1",
            "subject": "left_gate",
            "field": "status",
            "audience": "example/game",
            "observed": n,
            "value": value,
        }
        raw = archive_bytes(
            [row] + [row | {"subject": f"door_{i}"} for i in range(1, count)],
            row["audience"],
        )
        archive.write_bytes(raw)
        self.get.return_value.__enter__.return_value.read.return_value = raw
        self.path.write_text(
            release(
                self.key,
                row["audience"],
                n,
                archive=archive,
                url=f"https://github.com/example/game/releases/download/v{n}/game.cart",
            )
        )

    def note(self, **changes):
        return drive.prompt_note(self.home, self.event | changes)

    def test_owner_setup_checks_team_before_connecting(self):
        from tape import deck_history

        with patch.object(deck_history, "owner", return_value=True):
            (self.home / "setup.json").write_text('{"mode":"team"}')
            self.assertEqual(
                deck_history.team(self.home, {})["projects"][0]["status"], "detected"
            )
            self.get.assert_not_called()
            result = deck_history.team(self.home, {"scope": "game", **self.config})
            project = result["projects"][0]
            self.assertEqual(project["status"], "verified")
            self.assertEqual(project["findings"][0]["value"], "locked")
            self.get.reset_mock()
            self.assertEqual(deck_history.team(self.home, {}), result)
            self.get.assert_not_called()

    def test_signed_pages_and_revocation(self):
        from tape.citations import sources

        self.issue(2, "open", 6)
        drive.configure(self.home, "game", **self.config)
        args = {"scope": "game", "records": True}
        first = drive.recall(self.home, **args)
        last = drive.recall(self.home, **first["next"])
        self.assertIsNone(last["next"])
        refs = sources("drive_recall", first) + sources("drive_recall", last)
        self.assertEqual([ref["arguments"]["turn"] for ref in refs], list(range(6)))
        for ref in refs:
            self.assertEqual(
                sources("drive_recall", drive.recall(self.home, **ref["arguments"])),
                [ref],
            )
        for opts in ({"offset": 1}, {"question": "why"}, {"turn": 0}, {"scope": ""}):
            with self.assertRaises(ValueError):
                drive.recall(self.home, **(args | opts))
        self.issue(3, "open", 6)
        self.assertTrue(drive.recall(self.home, **first["next"])["restart"])
        second = drive.recall(self.home, **args)
        self.path.write_text(release(self.key, "example/game", 4))
        self.assertTrue(drive.recall(self.home, **second["next"])["restart"])
        self.assertEqual(drive.recall(self.home, **args)["records"], [])

    def test_pinned_and_scoped(self):
        self.assertEqual(drive.recall(self.home)["projects"], [])
        self.assertFalse(self.note())
        self.get.assert_not_called()
        drive.configure(self.home, "game", **self.config)
        self.assertFalse(self.note())
        self.assertEqual(drive.recall(self.home)["projects"], ["game"])
        found = handle(
            self.home,
            {
                "action": "drive",
                "filters": {"scope": "game", "question": self.event["prompt"]},
            },
        )
        self.assertEqual(found["evidence"]["finding"]["value"], "locked")
        drive.configure(self.home, "game", **self.config, automatic=True)
        self.assertIn("locked", self.note())
        for q in (
            "Open the left gate",
            "What is my left gate status?",
            "What is the left gate status on level 2?",
            "What was the prior left gate status?",
        ):
            self.assertFalse(self.note(prompt=q))
        self.assertFalse(self.note(cwd=str(self.home)))
        self.projects.write_text(json.dumps({"game": str(self.home)}))
        self.assertFalse(self.note())
        self.assertEqual(drive.recall(self.home)["projects"], [])
        self.get.assert_called_once()

    def test_new_manifest_and_withdrawal(self):
        drive.configure(self.home, "game", **self.config, automatic=True)
        catalog = drive.recall(self.home, "game")["catalog"]
        old = self.path.read_bytes()
        self.issue(2, "open")
        self.assertFalse(self.note())
        self.get.assert_called_once()
        self.assertEqual(drive.refresh(self.home), {"ready": 1, "errors": 0})
        self.assertEqual(self.get.call_count, 2)
        self.assertIn("open", self.note())
        with self.assertRaises(ValueError):
            drive.recall(self.home, "game", sha256=catalog["sha256"], turn=0)
        self.path.write_text(release(self.key, "example/game", 3))
        self.assertFalse(self.note())
        self.assertEqual(drive.recall(self.home, "game")["catalog"]["fields"], [])
        self.path.write_bytes(old)
        self.assertFalse(self.note())
        self.assertEqual(drive.refresh(self.home)["errors"], 1)
        drive.configure(self.home, "game", disconnect=True)
        self.assertEqual(drive.recall(self.home)["projects"], [])
        with self.assertRaises(KeyError):
            drive.recall(self.home, "game")

    def test_no_implicit_trust(self):
        with self.assertRaises(ValueError):
            drive.configure(self.home, "game", **(self.config | {"minimum": 2}))
        self.assertFalse((self.home / "drive.json").exists())
        self.path.write_text("{}")
        with self.assertRaises(KeyError):
            drive.configure(self.home, "game", **self.config)
        self.get.assert_not_called()

    def test_citation_reopens_pinned_turn_before_withdrawal(self):
        from tape.citations import sources

        drive.configure(self.home, "game", **self.config)
        found = drive.recall(self.home, "game", question=self.event["prompt"])
        refs = sources("drive_recall", found)
        self.assertEqual(len(refs), 1)
        args = refs[0]["arguments"]
        self.assertNotIn("locked", str(refs))
        self.assertEqual(sources("drive_recall", drive.recall(self.home, **args)), refs)
        self.path.write_text(release(self.key, "example/game", 2))
        with self.assertRaises(ValueError):
            drive.recall(self.home, **args)

    def test_discovery_cached_only(self):
        from tape.discovery_map import find

        drive.configure(self.home, "game", **self.config)
        self.get.reset_mock()
        self.assertTrue(find(self.home)["leads"][0]["configured_only"])
        question = self.event["prompt"]
        (lead,) = find(self.home, question)["leads"]
        self.assertEqual(lead["tool"], "drive_recall")
        self.assertNotIn("locked", str(lead))
        self.assertEqual(
            drive.recall(self.home, **lead["arguments"])["evidence"]["finding"][
                "value"
            ],
            "locked",
        )
        self.assertFalse(find(self.home, question, as_of="2026-01-01")["leads"])
        self.issue(2, "open")
        result = find(self.home, question)
        self.assertEqual(result["unavailable_sources"], ["drive_recall"])
        self.assertFalse(result["leads"])
        self.get.assert_not_called()
