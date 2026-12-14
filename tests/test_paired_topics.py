import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import approved, local_history
from tape.deck import snapshot
from tape.machines import accept, packet, peer, views
from tape.studio import ingest


def deliver(a, b):
    raw = json.dumps(packet(a, a.name)).encode()
    accept(b, b.name, raw)
    return raw


def setup(home, other, quote):
    home.mkdir()
    projects = {"story": "/" + home.name + "/story"}
    (home / "machine").write_text(home.name)
    (home / "projects.json").write_text(json.dumps(projects))
    (home / "pair.json").write_text(json.dumps({"peer": other.name}))
    path = home / ".claude/projects/sample.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "type": "user",
                "cwd": projects["story"],
                "timestamp": "2026-01-02T00:00:00Z",
                "message": {"content": quote},
            }
        )
        + "\n"
    )
    ingest(home, projects, home)


class PairedTopics(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a, self.b = [Path(tmp.name) / m for m in ["Laptop", "Desktop"]]
        setup(self.a, self.b, "The gate is still locked.")
        setup(self.b, self.a, "The gate is wide open.")
        self.event = {
            "hook_event_name": "UserPromptSubmit",
            "cwd": "/Desktop/story",
            "prompt": "What about the left gate?",
        }

    def save(self, home, **opts):
        key = local_history.browse(home, "story", user=home)["rows"][0]["review_key"]
        params = {
            "home": home,
            "scope": "story",
            "key": key,
            "topic": "left gate",
        } | opts
        with patch.object(Path, "home", return_value=home):
            result = approved.review(**params)
            return approved.review(**params, approval=result["approval"])

    def test_additional_phrases_are_bound_to_shared_approval(self):
        a, b = self.a, self.b
        deliver(b, a)
        self.save(a, topic="gate status", automatic=True, variants=True)
        self.save(a, topic="gate status", key="", share=True, keep=True)
        packet_data = deliver(a, b)
        q = self.event | {"prompt": "What was the status of the gate?"}
        self.assertIn("still locked", approved.prompt_note(b, q))
        tampered = json.loads(packet_data)
        tampered["shared"]["story"]["topics"]["gate status"]["prompt_phrases"] = [
            "unrelated trigger"
        ]
        tampered["generated_ns"] += 1
        with self.assertRaises(ValueError):
            accept(b, b.name, json.dumps(tampered).encode())
        self.assertFalse(
            approved.prompt_note(
                b, self.event | {"prompt": "What about unrelated trigger?"}
            )
        )
        self.save(a, topic="gate status", key="", keep=True)
        deliver(a, b)
        self.assertFalse(approved.prompt_note(b, q))

    def test_automatic_revision_requires_explicit_permission_and_one_event(self):
        a, b = self.a, self.b
        deliver(b, a)
        log = a / ".claude/projects/sample.jsonl"

        def row(second, kind, content, **extra):
            return (
                json.dumps(
                    {
                        "type": kind,
                        "cwd": "/Laptop/story",
                        "timestamp": f"2026-01-02T00:00:{second:02d}Z",
                        "message": {"content": content},
                        **extra,
                    }
                )
                + "\n"
            )

        def report(second, sha):
            call = {
                "type": "tool_use",
                "id": str(second),
                "name": "Bash",
                "input": {"command": "git commit -m private"},
            }
            result = {"type": "tool_result", "tool_use_id": str(second)}
            return row(second, "assistant", [call]) + row(
                second,
                "user",
                [result],
                toolUseResult={"stdout": f"[main {sha}] private"},
            )

        log.write_text(
            log.read_text()
            + row(1, "user", "The latch is tighter.")
            + row(2, "user", "Keep this one out.")
            + report(3, "abcdef12")
            + row(4, "user", "The lock is broken.")
            + report(5, "abcdef123")
        )
        hits = local_history.browse(
            a, "story", dialogue=True, ranking="before_commit", user=a
        )["rows"]
        self.assertEqual(len(hits), 4)

        def params(hit):
            return {
                "key": hit["review_key"],
                "report_key": hit["commit_report"]["tool_sha256"],
                "automatic": True,
                "share": True,
            }

        q = "What did I say before commit abcdef12?"

        def note(text=q, where="/Desktop/story"):
            return approved.prompt_note(b, self.event | {"prompt": text, "cwd": where})

        self.save(a, **params(hits[-1]))
        deliver(a, b)
        self.assertFalse(note())
        with patch.object(Path, "home", return_value=a):
            args = params(hits[-1])
            card = approved.review(a, "story", "left gate", **args)
            with self.assertRaises(ValueError):
                approved.review(
                    a,
                    "story",
                    "left gate",
                    **args,
                    by_revision=True,
                    approval=card["approval"],
                )
            with self.assertRaises(ValueError):
                approved.review(
                    a,
                    "story",
                    "left gate",
                    **(args | {"automatic": False}),
                    by_revision=True,
                )
        self.save(a, **params(hits[-2]), topic="gate latch", by_revision=True)
        self.save(a, **params(hits[-1]), by_revision=True)
        self.save(a, **params(hits[1]), topic="omitted detail")
        shared = json.loads(deliver(a, b))
        text = note()
        payload = json.loads(text[text.index("{") :])
        self.assertEqual(
            [r["topic"] for r in payload["report_topics"]], ["left gate", "gate latch"]
        )
        self.assertEqual(
            [r["statements"][0]["line"] for r in payload["report_topics"]], [1, 2]
        )
        self.assertNotIn("Keep this one out", text)
        self.assertNotIn("private", text)
        self.assertFalse(note(where="/wrong"))
        self.assertFalse(note("What did I say before abcdef1?"))
        self.assertFalse(note("What did I say before abcdef12 and abcdef13?"))
        self.assertFalse(note("Can you revert abcdef12?"))
        self.assertFalse(
            note("What did I say before abcdef12 as of 2026-01-02T00:00:02Z?")
        )
        self.assertIn(
            "tighter",
            note("As of 2026-01-02T00:00:03Z, what did I say before ABCDEF12?"),
        )
        self.assertNotIn(
            "abcdef12",
            str(approved.recall(b, "story", "left gate", as_of="2026-01-02T00:00:02Z")),
        )
        with patch(
            "tape.approved.time.time",
            return_value=payload["report_topics"][0]["peer_snapshot"] + 301,
        ):
            self.assertFalse(note())
        shared["generated_ns"] += 1
        shared["shared"]["story"]["topics"]["left gate"]["report_questions"] = [
            "arbitrary prompt"
        ]
        with self.assertRaises(ValueError):
            accept(b, b.name, json.dumps(shared).encode())
        self.save(a, **params(hits[0]), topic="different event", by_revision=True)
        deliver(a, b)
        self.assertFalse(note())
        self.save(a, key="", keep=True, topic="different event")
        deliver(a, b)
        self.assertIn("tighter", note())
        for name in ("left gate", "gate latch"):
            self.save(a, key="", keep=True, topic=name)
        deliver(a, b)
        self.assertFalse(note())

    def test_optional_later_report(self):
        from tape.citations import limitations
        from tape.commit_context import REPORT_LIMITS

        a, b = self.a, self.b
        deliver(b, a)
        log = a / ".claude/projects/sample.jsonl"
        stamp = {"cwd": "/Laptop/story", "timestamp": "2026-01-02T00:01:00Z"}
        call = {
            "type": "tool_use",
            "id": "one",
            "name": "Bash",
            "input": {"command": "git commit -m private-command"},
        }
        out = {"type": "tool_result", "tool_use_id": "one"}
        raw = log.read_text() + "".join(
            json.dumps(stamp | r) + "\n"
            for r in [
                {
                    "type": "assistant",
                    "message": {"role": "assistant", "content": [call]},
                },
                {
                    "type": "user",
                    "message": {"content": [out]},
                    "toolUseResult": {
                        "stdout": "[private-branch abcdef12] private-subject"
                    },
                },
            ]
        )
        log.write_text(raw)
        hit = local_history.browse(
            a, "story", dialogue=True, ranking="before_commit", user=a
        )["rows"][0]
        self.save(a)
        self.assertNotIn(
            "commit_report", approved.recall(a, "story", "left gate")["record"]
        )
        params = {
            "scope": "story",
            "topic": "left gate",
            "key": hit["review_key"],
            "report_key": hit["commit_report"]["tool_sha256"],
            "automatic": True,
        }
        with patch.object(Path, "home", return_value=a):
            card = approved.review(a, **params)
            log.write_text(raw.replace("private-subject", "modified-subject"))
            with self.assertRaises(ValueError):
                approved.review(a, **params, approval=card["approval"])
            log.write_text(raw)
            approved.review(a, **params, approval=card["approval"])
        self.assertNotIn(b"abcdef12", deliver(a, b))
        self.save(a, key="", keep=True, share=True)
        shared = deliver(a, b)
        self.assertNotIn(b"private-", shared)
        self.assertIn(b"abcdef12", shared)
        for home in [a, b]:
            result = approved.recall(home, "story", query="abcdef1")["candidates"][0]
            self.assertEqual(result["record"]["commit_report"], hit["commit_report"])
            self.assertIn(
                REPORT_LIMITS, limitations("approved_recall", result)[0]["limits"]
            )
            before = "2026-01-02T00:00:59Z"
            past = approved.recall(home, "story", "left gate", as_of=before)["record"]
            self.assertTrue(past["statements"])
            self.assertNotIn("commit_report", past)
            self.assertFalse(
                approved.recall(home, "story", query="abcdef12", as_of=before)[
                    "candidates"
                ]
            )
            self.assertIn(
                "commit_report",
                approved.recall(home, "story", "left gate", as_of=stamp["timestamp"])[
                    "record"
                ],
            )
        self.save(a, topic="gate feedback")
        first = approved.recall(
            a, "story", query="What gate feedback came before abcdef12?"
        )["candidates"][0]
        self.assertEqual(first["topic"], "left gate")
        self.assertIn(REPORT_LIMITS, approved.prompt_note(b, self.event))
        self.assertFalse(
            approved.prompt_note(
                b, self.event | {"prompt": "What about the left gate at 1234567?"}
            )
        )
        for change in [
            {"tool_line": 1},
            {"timestamp": 0},
            {"prefix": "invalid"},
            {"limits": ""},
            {"tool_sha256": "x"},
            {"extra": "no"},
        ]:
            bad = json.loads(shared)
            bad["generated_ns"] += 1
            bad["shared"]["story"]["topics"]["left gate"]["commit_report"].update(
                change
            )
            with self.assertRaises(ValueError):
                accept(b, b.name, json.dumps(bad).encode())
        self.save(a, key="", keep=True)
        deliver(a, b)
        self.assertFalse(approved.recall(b, "story", query="abcdef12")["candidates"])

    def test_share_then_stop(self):
        a, b = self.a, self.b
        with self.assertRaises(ValueError):
            self.save(a, share=True)
        deliver(b, a)
        self.save(a, automatic=True)
        self.assertNotIn(b"locked", deliver(a, b))
        self.save(a, key="", keep=True, share=True)
        old = deliver(a, b)
        self.assertNotIn(b"/Desktop", old)
        self.assertNotIn("locked", json.dumps(peer(b)))
        self.assertNotIn("locked", json.dumps(snapshot(views(b, b.name))))
        self.assertNotIn(b"locked", deliver(b, a))
        record = approved.recall(b, "story", "left gate")
        self.assertEqual(record["origin"], "peer")
        self.assertEqual(record["peer"], "Laptop")
        self.assertIn("locked", approved.prompt_note(b, self.event))
        with patch(
            "tape.approved.time.time", return_value=record["peer_snapshot"] + 305
        ):
            self.assertFalse(approved.prompt_note(b, self.event))
        self.save(a, key="", keep=True)
        deliver(a, b)
        self.assertTrue(approved.recall(a, "story", "left gate")["record"])
        self.assertFalse(approved.recall(b, "story", "left gate")["record"])
        with self.assertRaises(ValueError):
            accept(b, b.name, old)
        self.assertFalse(approved.prompt_note(b, self.event))

    def test_browse_conflicts_and_withdrawal_across_pages(self):
        a, b = self.a, self.b
        deliver(b, a)
        self.save(b)
        for name in ["left", "east", "west", "back", "south"]:
            self.save(a, topic=name + " gate", share=True)
        deliver(a, b)
        page = approved.recall(b, "story", records=True)
        deliver(a, b)
        last = approved.recall(b, **page["next"])
        rows = page["records"] + last["records"]
        self.assertEqual(len(rows), 5)
        conflict = next(row for row in rows if row["topic"] == "left gate")
        self.assertEqual(set(conflict["alternatives"]), {"local", "peer"})
        self.assertNotIn("destination", str(rows))
        self.save(a, key="")
        deliver(a, b)
        self.assertTrue(approved.recall(b, **page["next"])["restart"])
        self.assertFalse(approved.recall(b, "story", "left gate").get("conflict"))

    def test_conflict_and_removal(self):
        a, b = self.a, self.b
        deliver(b, a)
        self.save(a, automatic=True, share=True)
        deliver(a, b)
        self.save(b, automatic=True, share=True)
        deliver(b, a)
        for home in (a, b):
            answer = approved.recall(home, "story", "left gate")
            self.assertTrue(answer["conflict"])
            self.assertTrue(
                approved.recall(home, "story", "left gate", as_of="2026-01-02")[
                    "conflict"
                ]
            )
            self.assertFalse(
                approved.recall(home, "story", "left gate", as_of="2026-01-01")[
                    "record"
                ]
            )
            self.assertEqual(
                approved.recall(home, "story", query="gate")["candidates"], [answer]
            )
            self.assertIsNone(answer["record"])
            self.assertEqual(set(answer["alternatives"]), {"local", "peer"})
        self.assertFalse(approved.prompt_note(b, self.event))
        self.save(a, key="")
        deliver(a, b)
        self.assertIn("wide open", approved.prompt_note(b, self.event))

    def test_moved_project_and_untrusted_fields(self):
        a, b = self.a, self.b
        deliver(b, a)
        self.save(a, share=True)
        deliver(a, b)
        self.assertFalse(approved.prompt_note(b, self.event))
        bad = packet(a, a.name)
        bad["shared"]["story"]["topics"]["left gate"]["raw"] = "never"
        with self.assertRaises(ValueError):
            accept(b, b.name, json.dumps(bad).encode())
        (b / "projects.json").write_text(json.dumps({"story": "/moved"}))
        self.assertFalse(approved.recall(b, "story")["topics"])
        deliver(b, a)
        self.assertNotIn(b"locked", deliver(a, b))
        self.assertFalse(approved.recall(b, "story")["topics"])

    def test_peer_refresh_updates_time_without_returning_quotes(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from tape.record_pages import read_collection

        a, b = self.a, self.b
        deliver(b, a)
        self.save(a, share=True)
        deliver(a, b)
        first = approved.recall(b, "story", records=True)
        old = {"tool": "approved_recall", "records": first["records"]}
        old["records"][0]["peer_snapshot"] = "outdated"
        probe = approved.recall(b, "story", records=True, fingerprints=True)
        self.assertNotIn("left gate", str(probe))
        session = SimpleNamespace(
            call_tool=AsyncMock(
                return_value=SimpleNamespace(isError=False, structuredContent=probe)
            )
        )
        fresh = asyncio.run(
            read_collection(session, "approved_recall", scope="story", previous=old)
        )
        session.call_tool.assert_awaited_once()
        self.assertEqual(
            fresh["records"], approved.recall(b, "story", records=True)["records"]
        )
        self.assertEqual(old["records"][0]["peer_snapshot"], "outdated")
