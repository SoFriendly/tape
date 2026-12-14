import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tape.report_bracket import bracket, failure_window
from tape.studio import handle


def row(
    turn,
    result="passed",
    agent="claude",
    session="a",
    machine="laptop",
    runner="pytest",
    timestamp=None,
    **fields,
):
    return {
        "subject": runner,
        "state": dict(result=result, **fields),
        "source": {
            "turn": turn,
            "session": session * 64,
            "agent": agent,
            "timestamp": turn if timestamp is None else timestamp,
        },
        "machine": machine,
    }


class Brackets(TestCase):
    def test_ordinal_cutoff_isolation(self):
        rows = [
            row(0, passed=12),
            row(1, session="b"),
            row(2, agent="other"),
            row(3, machine="desk"),
            row(4, runner="unittest"),
            row(5, "failed"),
            row(6, self_reported=True),
            row(7, "failed"),
            row(8, passed=22),
            row(9, "failed", self_reported=True),
        ]
        rows.reverse()

        def get(**kw):
            return failure_window(rows, "demo", "pytest", **kw)

        data = get()
        self.assertEqual(data["failure"]["turn"], 7)
        self.assertEqual(data["previous_pass"]["passed"], 12)
        self.assertEqual(data["next_pass"]["passed"], 22)
        self.assertEqual(get(occurrence=1)["failure"]["turn"], 5)
        self.assertEqual(get(before=7)["failure"]["turn"], 5)
        self.assertIsNone(get(before=8)["next_pass"])
        for opts in ({"occurrence": -3}, {"before": 5}, {"machine": "desk"}):
            self.assertEqual(get(**opts)["status"], "missing")
        with self.assertRaises(ValueError):
            get(occurrence=0)
        with self.assertRaises(ValueError):
            get(before=float("nan"))

    def test_ties_and_unrelated_domain(self):
        rows = [
            row(3, "away", runner="door"),
            row(4, "home", runner="door", timestamp=3),
        ]

        def find():
            return bracket(
                rows,
                lambda r: r["state"]["result"] == "home",
                lambda r: r["state"]["result"] == "away",
            )

        self.assertEqual(find()["previous"], rows[0])
        rows.append(row(4, "home", runner="door", timestamp=3))
        self.assertEqual(find()["status"], "ambiguous_turn")
        rows.append(row(6, "home", runner="door", timestamp=3, machine="tablet"))
        self.assertEqual(find()["status"], "ambiguous_time")

    def test_peer_only(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "projects.json").write_text("{}")
            (home / "pair.json").write_text(json.dumps({"peer": "phone"}))
            (home / "machine").write_text("desk")
            r = row(9, "failed")
            del r["machine"]
            (home / "peer.json").write_text(
                json.dumps({"machine": "phone", "time": 22, "reports": {"demo": [r]}})
            )
            args = {
                "action": "failure",
                "scope": "demo",
                "runner": "pytest",
                "machine": "",
                "occurrence": -1,
                "before": None,
            }
            data = handle(home, args)
            self.assertEqual(data["machine"], "phone")
            self.assertIsNone(data["previous_pass"])
            self.assertIsNone(data["next_pass"])
            with self.assertRaises(ValueError):
                handle(home, args | {"scope": "unknown"})


class AutomaticLookup(TestCase):
    def test_scoped_failure_question(self):
        from tape.host import combined_context
        from tape.personal import Personal
        from tape.session_reports import capture

        with TemporaryDirectory() as tmp:
            memory = Personal(Path(tmp), "demo")
            rows = [
                row(1),
                row(2, "failed"),
                row(3),
                row(4, "failed"),
                row(5, session="b"),
            ]
            for r in rows:
                del r["machine"]
            capture(memory, rows)
            first = "What passed before and after the first pytest failure?"
            latest = "Show me the reports around the latest pytest failure."

            def note(q):
                text = memory.context(q)
                return json.loads(text[text.index("{") :])

            self.assertEqual(note(first)["next_pass"]["turn"], 3)
            self.assertIsNone(note(latest)["next_pass"])
            self.assertEqual(combined_context(memory, first, {}), memory.context(first))
            for q in [
                "What passed before and after the first pytest failure on staging?",
                "Show me the reports around the first platformio failure.",
                "Show me the passes around the third pytest failure.",
                "Run pytest",
                "What passed before and after the first failure?",
                "What passed before and after the first pytest failure? Then deploy.",
            ]:
                self.assertFalse(memory.context(q))
            memory.observe(
                "pytest",
                {"result": "passed", "private": "text"},
                agent="local",
                session_id="s",
                turn=7,
                timestamp=7,
            )
            self.assertFalse(memory.context(first))
