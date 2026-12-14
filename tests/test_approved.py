import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import approved, local_history
from tape.machines import packet
from tape.studio import handle, ingest


class Approved(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        projects = {"book": "/book", "other": "/other"}
        (self.home / "projects.json").write_text(json.dumps(projects))
        self.log = self.home / ".claude/projects/log.jsonl"
        self.log.parent.mkdir(parents=True)
        with self.log.open("w") as f:
            for i, text in enumerate(
                [
                    "The left gate is still locked",
                    "The left gate is not still locked",
                    "I prefer morning walks",
                    "password: private",
                ]
            ):
                print(
                    json.dumps(
                        {
                            "type": "user",
                            "cwd": "/book",
                            "timestamp": f"2026-01-01T00:00:0{i}Z",
                            "message": {"content": text},
                        }
                    ),
                    file=f,
                )
        self.assertEqual(ingest(self.home, projects, self.home)["errors"], 0)
        self.patch = patch.object(Path, "home", return_value=self.home)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.rows = local_history.browse(self.home, "book", dialogue=True)["rows"]
        self.params = {
            "home": self.home,
            "scope": "book",
            "topic": "left gate",
            "key": self.rows[-1]["review_key"],
        }
        self.event = {
            "hook_event_name": "UserPromptSubmit",
            "cwd": "/book",
            "prompt": "What about the left gate?",
        }

    def save(self, **kwargs):
        args = self.params | kwargs
        preview = approved.review(**args)
        return approved.review(**args, approval=preview["approval"])

    def test_pages_preserve_date_and_recheck_approval(self):
        from tape.citations import sources

        for name in ("left", "right", "center", "south", "north", "east"):
            self.save(topic=name + " gate")

        def page(**args):
            return handle(self.home, {"action": "approved", **args})

        args = {"scope": "book", "as_of": "2026-01-01T00:00:00Z", "records": True}
        first = page(**args)
        last = page(**first["next"])
        self.assertEqual(first["total"], 6)
        self.assertEqual(len(first["records"]), 4)
        self.assertIsNone(last["next"])
        rows = first["records"] + last["records"]
        self.assertEqual(
            [r["topic"] for r in rows], approved.recall(self.home, "book")["topics"]
        )
        self.assertNotIn("not still", str(rows))
        self.assertNotIn("morning", str(rows))
        for part in (first, last):
            refs = sources("approved_recall", part)
            self.assertEqual(len(refs), len(part["records"]))
            for ref in refs:
                self.assertEqual(ref["arguments"]["as_of"], args["as_of"])
                self.assertEqual(
                    sources("approved_recall", page(**ref["arguments"])), [ref]
                )
        for extra in (
            {"owner": True},
            {"offset": True},
            {"offset": 1},
            {"topic": "left gate"},
            {"query": "gate"},
            {"outcome": "problem"},
        ):
            with self.assertRaises(ValueError):
                approved.recall(self.home, **args, **extra)
        self.save(key="")
        self.assertTrue(page(**first["next"])["restart"])
        self.assertEqual(page(**args)["total"], 5)

    def test_question_without_topic(self):
        def ask(query, scope="book"):
            return handle(
                self.home, {"action": "approved", "scope": scope, "query": query}
            )["candidates"]

        self.assertEqual(ask("locked"), [])
        self.save()
        self.assertEqual(
            ask("Was it locked?"), [approved.recall(self.home, "book", "left gate")]
        )
        self.assertEqual(ask("locked", "other"), [])
        self.assertEqual(ask("Do I prefer walks?"), [])
        self.assertEqual(ask("what about it?"), [])
        with self.assertRaises(ValueError):
            approved.recall(self.home, "book", "left gate", query="locked")

    def test_two_step_and_correction(self):
        preview = approved.review(**self.params)
        self.assertEqual([s["line"] for s in preview["proposed"]["statements"]], [1, 2])
        self.assertEqual(approved.recall(self.home, "book")["topics"], [])
        with self.assertRaises(ValueError):
            approved.review(**self.params, automatic=True, approval=preview["approval"])
        self.save()
        response = handle(
            self.home, {"action": "approved", "scope": "book", "topic": "LEFT GATE"}
        )
        self.assertEqual(response["record"], preview["proposed"])
        self.assertNotIn("morning", json.dumps(response))
        self.assertFalse(approved.prompt_note(self.home, self.event))
        self.assertNotIn("locked", json.dumps(packet(self.home, "Laptop")))
        self.assertIsNone(approved.recall(self.home, "other", "left gate")["record"])
        self.assertEqual(
            next((self.home / "approved").glob("*.cart")).stat().st_mode & 0o777, 0o600
        )

    def test_source_cutoff(self):
        self.save(automatic=True)
        first = "2026-01-01T00:00:00Z"
        for value in (
            first,
            "2025-12-31T19:00:00-05:00",
            "2026-01-01T00:00:00.999999Z",
        ):
            result = handle(
                self.home,
                {
                    "action": "approved",
                    "scope": "book",
                    "topic": "left gate",
                    "as_of": value,
                },
            )
            self.assertEqual(result["as_of"], value)
            self.assertEqual([r["line"] for r in result["record"]["statements"]], [1])
            self.assertNotIn("last_approved_change", result)
            self.assertNotIn("not still locked", json.dumps(result))
        self.assertFalse(
            approved.recall(self.home, "book", as_of="2025-12-31")["topics"]
        )
        self.assertFalse(
            approved.recall(self.home, "book", outcome="problem", as_of="2025-12-31")[
                "matches"
            ]
        )
        self.assertIn(
            "last_approved_change",
            approved.recall(self.home, "book", "left gate", as_of="2026-01-01"),
        )
        for text in (
            f"What about the left gate as of {first}?",
            f"As of {first}, what about the left gate?",
        ):
            note = approved.prompt_note(self.home, self.event | {"prompt": text})
            self.assertIn("still locked", note)
            self.assertNotIn("not still locked", note)
            self.assertIn(first, note)
            search = approved.recall(self.home, "book", query=text)
            self.assertEqual(search["as_of"], first)
            self.assertEqual(len(search["candidates"]), 1)
            self.assertNotIn("not still locked", json.dumps(search))
        for value in (
            "yesterday",
            "2026-02-30",
            "2026-01-01T00:00",
            "2026-01-01T00:00:00+25:00",
            "2026-01-01 as of 2026-03-01",
            None,
            0,
        ):
            with self.assertRaises(ValueError):
                approved.recall(self.home, "book", "left gate", as_of=value)
            self.assertFalse(
                approved.prompt_note(
                    self.home,
                    self.event | {"prompt": f"What about the left gate as of {value}?"},
                )
            )
        with self.assertRaises(ValueError):
            approved.recall(
                self.home, "book", query="left gate as of 2026-01-02", as_of=first
            )
        self.assertIn("not still locked", approved.prompt_note(self.home, self.event))

    def test_wording_requires_separate_preview(self):
        params = self.params | {"topic": "gate status", "automatic": True}
        q = self.event | {"prompt": "What was the status of the gate?"}
        self.save(topic="gate status", automatic=True)
        self.assertFalse(approved.prompt_note(self.home, q))
        preview = approved.review(**params, variants=True)
        self.assertIn("status of the gate", preview["proposed"]["prompt_phrases"])
        with self.assertRaises(ValueError):
            approved.review(**params, approval=preview["approval"])
        for invalid in (1, "true", None):
            with self.assertRaises(ValueError):
                approved.review(**params, variants=invalid)
        with self.assertRaises(ValueError):
            approved.review(**self.params, variants=True)
        approved.review(**params, variants=True, approval=preview["approval"])
        note = approved.prompt_note(self.home, q)
        self.assertIn("not still locked", note)
        self.assertNotIn("prompt_phrases", note)
        earlier = approved.prompt_note(
            self.home,
            q | {"prompt": "What was the gate's status as of 2026-01-01T00:00:00Z?"},
        )
        self.assertIn("still locked", earlier)
        self.assertNotIn("not still locked", earlier)
        for text in (
            "What was the status of the gate in winter?",
            "Can you change the status of the gate?",
            "What was the status of the gate as of yesterday?",
            "What about the status of the other gate?",
            "Show the status of the gate and the bridge",
        ):
            self.assertFalse(
                approved.prompt_note(self.home, q | {"prompt": text}), text
            )
        self.save(topic="status of the gate")
        self.assertFalse(approved.prompt_note(self.home, q))
        self.save(topic="status of the gate", key="")
        self.save(topic="gate status", automatic=True)
        self.assertFalse(approved.prompt_note(self.home, q))

    def test_automatic_and_removal(self):
        self.save(automatic=True)
        self.assertIn("not still locked", approved.prompt_note(self.home, self.event))
        for change in [
            {"cwd": "/other"},
            {"prompt": "Open the left gate"},
            {"prompt": "What about the right gate?"},
            {"hook_event_name": "Other"},
        ]:
            self.assertFalse(approved.prompt_note(self.home, self.event | change))
        self.save(automatic=True, topic="gate lock")
        self.assertFalse(
            approved.prompt_note(
                self.home, self.event | {"prompt": "What about the left gate lock?"}
            )
        )
        self.log.unlink()
        self.save(key="")
        self.assertEqual(approved.recall(self.home, "book")["topics"], ["gate lock"])
        self.assertFalse(approved.prompt_note(self.home, self.event))

    def test_stale_approval(self):
        preview = approved.review(**self.params)
        self.save(key=self.rows[0]["review_key"])
        with self.assertRaises(ValueError):
            approved.review(**self.params, approval=preview["approval"])
        preview = approved.review(**self.params)
        self.log.write_text(self.log.read_text().replace("not still", "currently"))
        with self.assertRaises(ValueError):
            approved.review(**self.params, approval=preview["approval"])
        with self.assertRaises(ValueError):
            self.save(key="invented")
        with self.assertRaises(ValueError):
            self.save(topic="one")
        (self.home / "projects.json").write_text(json.dumps({"book": "/different"}))
        self.assertEqual(approved.recall(self.home, "book")["topics"], [])

    def test_wording_filter_respects_approval(self):
        self.log.write_text(
            self.log.read_text().replace("still locked", "a regression")
        )
        self.assertEqual(
            ingest(self.home, {"book": "/book", "other": "/other"}, self.home)[
                "errors"
            ],
            0,
        )

        def search(kind, query=""):
            return handle(
                self.home,
                {
                    "action": "approved",
                    "scope": "book",
                    "outcome": kind,
                    "query": query,
                },
            )["candidates"]

        rows = local_history.browse(
            self.home, "book", dialogue=True, outcome="regression"
        )["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["outcome_cues"], {"regression": "regression"})
        self.assertEqual(rows[0]["opposite_statements"][0]["source"]["turn"], 1)
        self.assertFalse(search("regression"))
        self.save(key=rows[0]["review_key"])
        result = search("regression", "gate")
        self.assertEqual(len(result[0]["record"]["statements"]), 2)
        self.assertEqual(search("correction"), result)
        self.assertFalse(search("regression", "unrelated"))
        self.assertFalse(search("improvement"))
        with self.assertRaises(ValueError):
            search("invalid")
        with self.assertRaises(ValueError):
            local_history.browse(self.home, "book", outcome=True)

    def test_keyword_search_in_owner_topics(self):
        self.save(topic="courtyard entrance")
        self.save(topic="entrance route", key=self.rows[0]["review_key"])

        def hits(query, **kw):
            return approved.recall(self.home, "book", query=query, **kw)["candidates"]

        answer = hits("What changed at the courtyard entrance?")[0]
        self.assertEqual(answer["topic"], "courtyard entrance")
        self.assertEqual(len(answer["record"]["statements"]), 2)
        self.assertNotIn("courtyard", str(answer["record"]))
        self.assertEqual(hits("courtyards"), [answer])
        self.assertFalse(hits("courtyard", outcome="improvement"))
        self.assertFalse(
            approved.prompt_note(
                self.home,
                self.event | {"prompt": "What changed at the courtyard entrance?"},
            )
        )
        self.save(topic="courtyard entrance", key="")
        self.assertFalse(hits("courtyard"))
