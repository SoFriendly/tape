import json
import threading
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import deck, deck_history, machines, studio
from tape import transcripts as tr


class OwnerLibrary(TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.user))
        self.home = self.user / ".local/share/tape-local"
        self.home.mkdir(parents=True)
        (self.home / "setup.json").write_text('{"mode":"personal","full_history":true}')
        self.root = self.user / "project"
        self.root.mkdir()
        (self.home / "personal.json").write_text('{"codex": true}')
        (self.home / "projects.json").write_text(json.dumps({"work": str(self.root)}))
        with tr.connect(tr.archive_path(self.user), write=True) as db:
            records = [
                tr.turn(
                    str(self.root),
                    "claude",
                    "id",
                    i,
                    1700000000 + i,
                    "user" if i == 0 else "assistant",
                    "retry timeout\nAPI_KEY=neverreturnthisvalue\n" + "x" * 2400
                    if i == 14
                    else f"message {i}",
                    "{}",
                )
                for i in range(36)
            ]
            for i in range(22):
                records.append(
                    tr.turn(
                        "",
                        "codex",
                        str(i),
                        0,
                        1700001000 + i,
                        "user",
                        "unassigned",
                        "{}",
                    )
                )
            tr.append(db, records)

    def browse(self, action, **args):
        return deck_history.browse(self.home, dict(action=action, **args))

    def test_owner_navigation(self):
        overview = self.browse("overview")
        self.assertEqual(overview["mode"], "personal")
        self.assertEqual(sum(a["sessions"] for a in overview["agents"]), 23)
        first = self.browse("sessions")
        self.assertTrue(first["more"])
        self.assertEqual(len(self.browse("sessions", offset=20)["items"]), 3)
        other = first["items"][0]
        self.assertIsNone(other["project"]["scope"])
        self.assertEqual(
            self.browse("conversation", page=other["page"])["items"][0]["text"],
            "unassigned",
        )
        (hit,) = self.browse("sessions", query="retry timeout")["items"]
        self.assertNotIn("neverreturn", str(hit))
        self.assertEqual(hit["project"]["scope"], "work")
        self.assertFalse(self.browse("sessions", agent="codex", query="retry")["items"])
        self.assertFalse(
            self.browse("sessions", folder=hit["project"]["id"], agent="codex")["items"]
        )
        result = self.browse("conversation", page=hit["page"])
        self.assertTrue(result["older"] and result["newer"])
        self.assertNotIn("neverreturn", str(result))
        row = result["items"][4]
        self.assertEqual(row["turn_index"], 14)
        self.assertEqual(
            self.browse("more", page=hit["page"], offset=row["next_offset"])["text"][
                -10:
            ],
            "x" * 10,
        )
        self.assertEqual(
            self.browse("conversation", page=hit["page"], direction="latest")["items"][
                -1
            ]["turn_index"],
            35,
        )
        with self.assertRaises(ValueError):
            self.browse("conversation", page=hit["page"], direction="raw")

    def test_team_is_explicit(self):
        with self.assertRaises(ValueError):
            deck_history.team(self.home, {})
        (self.home / "setup.json").write_text('{"mode":"team"}')
        (self.root / ".tape").mkdir()
        (self.root / ".tape/findings.json").write_text("{}")
        self.assertEqual(
            deck_history.team(self.home, {}),
            {"projects": [{"scope": "work", "status": "detected"}]},
        )
        self.assertFalse((self.home / "drive.json").exists())

    def test_library_is_owner_only(self):
        for owner in [None, self.home]:
            with deck.server(
                machines.views(self.home, "Local"), owner_home=owner
            ) as http:
                thread = threading.Thread(target=http.serve_forever, daemon=True)
                thread.start()
                try:
                    for key, expected in [("", 403), (http.key, 200 if owner else 404)]:
                        c = HTTPConnection("127.0.0.1", http.server_port, timeout=5)
                        c.request(
                            "POST",
                            "/library",
                            '{"action":"overview"}',
                            {"Authorization": "Bearer " + key},
                        )
                        self.assertEqual(c.getresponse().status, expected)
                        c.close()
                finally:
                    http.shutdown()
                    thread.join()

    def test_paired_launcher_keeps_private_library_local(self):
        paired = self.home.with_name("tape-studio")
        self.home.rename(paired)
        (paired / "machine").write_text("Laptop")
        (paired / "personal.json").write_text("{}")
        with patch.object(deck, "main") as launch:
            studio.open_deck(paired, ["--no-browser"])
            self.assertEqual(launch.call_args.kwargs["owner_home"], paired)
            self.assertEqual(launch.call_args.kwargs["argv"], ["--no-browser"])
        self.assertEqual(
            len(deck_history.browse(paired, {"action": "overview"})["agents"]), 2
        )
        (paired / "setup.json").write_text('{"mode":"personal","full_history":false}')
        with self.assertRaises(ValueError):
            deck_history.browse(paired, {"action": "overview"})
        (paired / "personal.json").unlink()
        with patch.object(deck, "main") as launch:
            studio.open_deck(paired)
            self.assertIsNone(launch.call_args.kwargs["owner_home"])
        paired.rename(self.home)
        paired.symlink_to(self.home)
        self.assertFalse(deck_history.owner(paired))
