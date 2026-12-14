import json
import os
import subprocess
import sys
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import approved, local_history, machines, pair, studio


class Pair(TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.a, self.b = [Path(tmp).resolve() / n for n in ("A", "B")]
        for user in (self.a, self.b):
            home = self.store(user)
            home.mkdir(parents=True, mode=0o700)
            projects = {
                "example": str(user / "personal-path"),
                "unselected": str(user / "hidden"),
            }
            (home / "projects.json").write_text(json.dumps(projects))
            (home / "machine").write_text("Local")
            log = user / ".claude/projects/feedback.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text(
                json.dumps(
                    {
                        "type": "user",
                        "cwd": projects["example"],
                        "timestamp": "2026-01-01T00:00:00Z",
                        "message": {
                            "content": "The longer timeout made retries worse."
                        },
                    }
                )
                + "\n"
            )
            for scope in projects:
                studio.handle(
                    home,
                    {
                        "action": "report",
                        "scope": scope,
                        "agent": "codex",
                        "runner": "pytest",
                        "result": "passed" if user == self.a else "failed",
                    },
                )
        self.sent = []
        self.enterContext(patch("tape.pair._ssh", side_effect=self.transport))
        self.enterContext(patch.object(Path, "home", return_value=self.a))
        self.home = self.store(self.a)
        self.other = self.store(self.b)

    def store(self, user):
        return user / ".local/share/tape-local"

    def transport(self, alias, request):
        self.assertEqual(alias, "desktop")
        self.sent.append(json.dumps(request))
        result = subprocess.run(
            [sys.executable, "-I", "-m", "tape.onboarding", "exchange"],
            cwd=self.b,
            env={"HOME": str(self.b), "PATH": os.environ["PATH"]},
            input=json.dumps(request),
            text=True,
            capture_output=True,
            check=True,
            timeout=10,
        )
        self.sent.append(result.stdout)
        return json.loads(result.stdout)

    def exchange(self, create=False):
        return pair.exchange(self.home, "laptop", "desktop", ["example"], create=create)

    def share(self, enabled):
        params = {
            "home": self.home,
            "scope": "example",
            "topic": "retry timeout",
            "share": enabled,
        }
        if enabled:
            params["key"] = local_history.browse(self.home, "example", dialogue=True)[
                "rows"
            ][0]["review_key"]
        else:
            params.update(key="", keep=True)
        card = approved.review(**params)
        approved.review(**params, approval=card["approval"])

    def test_projects_and_approvals(self):
        self.assertEqual(self.exchange(True), {"example": 1})
        for store, machine, outcome in (
            (self.home, "desktop", "failed"),
            (self.other, "laptop", "passed"),
        ):
            snapshot = machines.peer(store)
            self.assertEqual(snapshot["machine"], machine)
            self.assertEqual(list(snapshot["reports"]), ["example"])
            self.assertEqual(
                snapshot["reports"]["example"][0]["state"]["result"], outcome
            )
        for forbidden in (
            "unselected",
            "personal-path",
            "retries worse",
            str(self.a),
            str(self.b),
        ):
            self.assertNotIn(forbidden, str(self.sent))
        self.share(True)
        self.exchange()
        self.assertIn(
            "retries worse",
            str(approved.recall(self.other, "example", "retry timeout")),
        )
        self.share(False)
        self.exchange()
        self.assertNotIn(
            "retries worse",
            str(approved.recall(self.other, "example", "retry timeout")),
        )
        self.assertNotIn("retries worse", self.sent[-2])

    def test_unpair_then_no_replay(self):
        self.exchange(True)
        self.share(True)
        self.exchange()
        pair._once(self.other, Namespace(mode="unpair"))
        self.assertIsNone(machines.peer(self.other)["machine"])
        sent = len(self.sent)
        with self.assertRaises(subprocess.CalledProcessError):
            self.exchange()
        self.assertEqual(len(self.sent) - sent, 1)
        self.assertNotIn("packet", self.sent[-1])
        pair._once(self.home, Namespace(mode="unpair"))
        self.exchange(True)
        self.exchange()
        self.assertNotIn(
            "retries worse", str(machines.peer(self.other, include_shared=True))
        )

    def test_changed_folder_stops_before_report(self):
        self.exchange(True)
        original = machines.peer(self.home)
        (self.other / "projects.json").write_text(json.dumps({"example": "/different"}))
        with self.assertRaises(subprocess.CalledProcessError):
            self.exchange()
        self.assertNotIn("packet", self.sent[-1])
        self.assertEqual(machines.peer(self.home), original)

    def test_no_implicit_consent(self):
        args = Namespace(
            mode="pair", scope=["example"], host="desktop", name="laptop", yes=False
        )
        with patch("sys.stdin.isatty", return_value=False):
            pair._once(self.home, args)
        self.assertFalse(self.sent)
        self.assertFalse((self.home / "pair.json").exists())
