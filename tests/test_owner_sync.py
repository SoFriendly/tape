import json
import socket
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import owner_sync as sync
from tape import transcripts as tr


class OwnerSync(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.a, self.b = [self.root / n for n in ("one", "two")]
        for h, peer in [(self.a, self.b), (self.b, self.a)]:
            h.mkdir(mode=0o700)
            (h / "machine").write_text(h.name)
            (h / "pair-key").write_text("test-" + h.name)
            (h / "pair.json").write_text(json.dumps({"peer": peer.name}))
            (h / "projects.json").write_text(json.dumps({"app": str(h / "app")}))
            (h / "setup.json").write_text('{"full_history":true,"mode":"personal"}')
            self.add(h, 0)
            sync.configure(h, "all")

    def add(self, h, n, folder="app", text=None):
        with tr.connect(tr.archive_path(h), write=True) as db:
            tr.append(
                db,
                [
                    tr.turn(
                        str(h / folder),
                        "codex",
                        "same",
                        n,
                        1700000000 + n,
                        "user",
                        text or "Quartz renderer " + h.name,
                        "{}",
                    )
                ],
            )

    def exchange(self):
        def run(h, s, first):
            with s, s.makefile("rb") as r, s.makefile("wb") as w:
                return sync.session(h, tr.archive_path(h), r, w, initiator=first)

        a, b = socket.socketpair()
        for s in (a, b):
            s.settimeout(5)
        with ThreadPoolExecutor(2) as pool:
            jobs = [
                pool.submit(run, h, s, f)
                for h, s, f in [(self.a, a, True), (self.b, b, False)]
            ]
            return [x.result() for x in jobs]

    def test_backfill_and_retry(self):
        self.assertEqual(self.exchange(), [1, 1])
        self.assertEqual(self.exchange(), [0, 0])
        self.add(self.b, 1)
        self.assertEqual(self.exchange(), [1, 0])
        self.add(self.b, 1, text="correction")
        self.assertEqual(self.exchange(), [1, 0])
        with tr.connect(sync.replica(self.a)[0]) as db:
            self.assertEqual(
                [
                    tr.checked(r)["text"]
                    for r in db.execute("select * from turns order by id")
                ],
                ["Quartz renderer two", "correction"],
            )
        with tr.connect(tr.archive_path(self.a)) as db:
            self.assertEqual(db.execute("select count(*) from turns").fetchone()[0], 1)
        sync.configure(self.a, "off")
        self.assertIsNone(sync.replica(self.a))
        with self.assertRaises(ValueError):
            self.exchange()

    def test_select_and_revoke(self):
        self.add(self.a, 1, "private")
        for h in self.a, self.b:
            sync.configure(h, ["app"])
        self.assertEqual(self.exchange(), [1, 1])
        (self.b / "pair-key").write_text("another")
        self.assertIsNone(sync.replica(self.b))
        (self.a / "setup.json").write_text("{}")
        self.assertIsNone(sync.replica(self.a))

    def test_profile(self):
        native = self.root / ".local/share/tape-studio"
        native.mkdir(parents=True)
        self.assertEqual(sync.profile(self.root).name, "tape-local")
        (native / "run").touch()
        (native / "pair.json").touch()
        self.assertEqual(sync.profile(self.root), native)

    def test_deck_search_and_hook(self):
        from unittest.mock import patch

        from tape import deck_history, prior_work

        self.add(self.b, 1, text="Glacier indexing problem API_KEY=hiddenSecretValue")
        self.exchange()
        (self.a / "app").mkdir()
        (self.a / "personal.json").write_text('{"claude-code":false}')
        paths = {"app": str(self.a / "app")}
        with (
            patch.object(Path, "home", return_value=self.a),
            patch.object(deck_history, "owner", return_value=True),
        ):

            def browse(action, **kwargs):
                return deck_history.browse(self.a, dict(action=action, **kwargs))

            self.assertEqual(browse("overview")["machines"], ["one", "two"])
            self.assertEqual(len(browse("sessions")["items"]), 2)
            (item,) = browse("sessions", machine="two", query="Glacier")["items"]
            self.assertFalse(item["project"]["exportable"])
            self.assertNotIn(
                "hiddenSecretValue",
                str(browse("conversation", machine="two", page=item["page"])),
            )
            with tr.connect(tr.archive_path(self.a)) as db:

                def query(fn, **kwargs):
                    return sync.query(
                        self.a, db, paths, fn, dict(scope="app", **kwargs), True
                    )

                (hit,) = query(tr.search, query="Glacier")["hits"]
                self.assertEqual(hit["machine"], "two")
                self.assertNotIn("hiddenSecretValue", str(hit))
                self.assertEqual(
                    query(tr.seek, role="user")["anchor"]["page_id"], hit["page_id"]
                )
                self.assertNotIn(
                    "hiddenSecretValue",
                    str(query(tr.page_read, page_id=hit["page_id"])),
                )
                with self.assertRaises(ValueError):
                    sync.query(
                        self.a,
                        db,
                        {},
                        tr.page_read,
                        {"scope": "app", "page_id": hit["page_id"]},
                        False,
                    )
            note = prior_work.prompt_note(
                self.a,
                {
                    "transcript_path": str(self.a / ".claude/projects/new.jsonl"),
                    "session_id": "new",
                    "hook_event_name": "UserPromptSubmit",
                    "prompt": "Glacier indexing",
                    "cwd": paths["app"],
                },
            )
            self.assertIn(hit["page_id"], note)
