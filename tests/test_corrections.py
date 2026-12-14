import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tape import approved, corrections, local_history
from tape.machines import accept, packet
from tape.studio import ingest


class Corrections(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.remote = self.home / "second"
        self.remote.mkdir()
        self.projects = {"story": "/story", "other": "/other"}
        for root, host, peer in [
            (self.home, "Laptop", "Desktop"),
            (self.remote, "Desktop", "Laptop"),
        ]:
            (root / "machine").write_text(host)
            (root / "projects.json").write_text(json.dumps(self.projects))
            (root / "pair.json").write_text(json.dumps({"peer": peer}))
        accept(self.home, "Laptop", json.dumps(packet(self.remote, "Desktop")).encode())
        self.path = self.home / ".claude/projects/log.jsonl"
        self.path.parent.mkdir(parents=True)
        self.event = {
            "hook_event_name": "UserPromptSubmit",
            "cwd": "/story",
            "prompt": "What about the left gate?",
        }
        ctx = patch.object(Path, "home", return_value=self.home)
        ctx.start()
        self.addCleanup(ctx.stop)

    def append(self, quote, i, scope="/story"):
        with self.path.open("a") as f:
            print(
                json.dumps(
                    {
                        "type": "user",
                        "timestamp": f"2026-01-02T00:00:0{i}Z",
                        "cwd": scope,
                        "message": {"content": quote},
                    }
                ),
                file=f,
            )
        self.scan()

    def scan(self):
        self.assertFalse(ingest(self.home, self.projects, self.home)["errors"])

    def save(self, key=None, share=True):
        if key is None:
            key = local_history.browse(self.home, "story")["rows"][0]["review_key"]
        args = (self.home, "story", "left gate", key, True)
        preview = approved.review(*args, share=share)
        approved.review(*args, share=share, approval=preview["approval"])

    def send(self):
        raw = json.dumps(packet(self.home, "Laptop")).encode()
        accept(self.remote, "Desktop", raw)
        return raw

    def test_correction_indexed_before_first_approval(self):
        self.append("We chose red for left gate.", 1)
        key = local_history.browse(self.home, "story")["rows"][0]["review_key"]
        args = self.home, "story", "left gate", key
        options = {"automatic": True, "share": True}
        preview = approved.review(*args, **options)
        self.append("We chose blue for left gate.", 2, "/other")
        self.append("We chose red for left gate.", 3)
        self.assertEqual(approved.review(*args, **options), preview)
        self.append("We chose green for left gate.", 4)
        for opts in (options, options | {"approval": preview["approval"]}):
            with self.assertRaises(corrections.Superseded) as ctx:
                approved.review(*args, **opts)
            later = ctx.exception
            self.assertNotIn("green", str(later))
            item = local_history.review_message(
                self.home, "story", later.key, session=later.session
            )["rows"][0]
            self.assertEqual(item["quote"], "We chose green for left gate.")
            self.assertFalse(approved.prompt_note(self.home, self.event))
            self.assertFalse(approved.recall(self.home, "story")["topics"])
            self.assertNotIn(b"left gate", self.send())
        self.save(later.key, share=False)
        self.assertIn("green", approved.prompt_note(self.home, self.event))
        self.assertNotIn(b"green", self.send())

    def test_withdrawal_before_first_approval_and_reshare(self):
        self.append("I prefer blue for left gate.", 0)
        key = local_history.browse(self.home, "story")["rows"][0]["review_key"]
        self.save(key, share=False)
        # The same indexed source changes before the watcher's next poll.
        with self.path.open("a") as out:
            print(
                json.dumps(
                    {
                        "type": "user",
                        "timestamp": "2026-01-02T00:00:04Z",
                        "cwd": "/story",
                        "message": {"content": "Forget my preference for left gate."},
                    }
                ),
                file=out,
            )
        with self.assertRaises(corrections.Superseded):
            approved.review(self.home, "story", "left gate", "", keep=True, share=True)
        with self.assertRaises(corrections.Superseded):
            approved.review(self.home, "story", "second topic", key)
        self.assertNotIn(b"blue", self.send())

    def test_reversal_beyond_selected_pair(self):
        self.append("The left gate is still locked", 1)
        key = local_history.browse(self.home, "story")["rows"][0]["review_key"]
        self.append("The left gate is not still locked", 2)
        self.append("The left gate is still locked", 3)
        with self.assertRaises(corrections.Superseded):
            self.save(key)
        self.save(share=False)
        self.assertIn("still locked", approved.prompt_note(self.home, self.event))

    def test_reversal_stops_prompt_mcp_and_peer(self):
        self.append("The left gate is still locked", 0)
        self.save()
        self.scan()
        self.assertIn(b"still locked", self.send())
        self.assertIn("still locked", approved.prompt_note(self.remote, self.event))
        self.append("The left gate is not still locked", 1)
        self.scan()
        self.assertNotIn(b"locked", self.send())
        for root in (self.home, self.remote):
            self.assertIsNone(approved.recall(root, "story", "left gate")["record"])
            self.assertFalse(approved.recall(root, "story")["topics"])
            self.assertFalse(
                approved.recall(root, "story", as_of="2026-01-02T00:00:00Z")["topics"]
            )
            self.assertFalse(
                approved.recall(root, "story", query="locked")["candidates"]
            )
            self.assertFalse(approved.prompt_note(root, self.event))
        with self.assertRaises(ValueError):
            approved.review(self.home, "story", "left gate", "", keep=True, share=True)
        state = approved.recall(self.home, "story", owner=True)
        self.assertNotIn(
            "locked", json.dumps(state) + (self.home / "cursor.json").read_text()
        )
        self.save(state["paused"]["left gate"], share=False)
        self.scan()
        record = approved.recall(self.home, "story", "left gate")["record"]
        self.assertEqual([s["line"] for s in record["statements"]], [1, 2])
        self.assertNotIn(b"locked", self.send())

    def test_cross_agent_preference_and_decision(self):
        for i, (original, later) in enumerate(
            [
                (
                    "I prefer blue for morning walks",
                    "I now prefer red for morning walks",
                ),
                (
                    "We decided on stone for outer walls",
                    "We reversed the decision for outer walls",
                ),
            ]
        ):
            self.append(original, i + 1)
            self.save()
            path = self.home / ".codex/sessions" / f"new{i}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            meta = {"type": "session_meta", "payload": {"cwd": "/story"}}
            msg = {
                "type": "response_item",
                "timestamp": f"2026-02-0{i + 1}T00:00:00Z",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": later}],
                },
            }
            path.write_text(json.dumps(meta) + "\n" + json.dumps(msg) + "\n")
            self.scan()
            self.assertFalse(approved.prompt_note(self.home, self.event))
            self.assertNotIn(later, json.dumps(packet(self.home, "Laptop")))
            self.assertIn(
                "left gate", approved.recall(self.home, "story", owner=True)["paused"]
            )
            path.unlink()

    def select_context(self, earlier, reply):
        self.append(earlier, 0)
        self.append(reply, 1)
        last, first = local_history.browse(self.home, "story", dialogue=True)["rows"]
        args = self.home, "story", "left gate", last["review_key"]
        opts = {"context_key": first["review_key"], "automatic": True, "share": True}
        preview = approved.review(*args, **opts)
        approved.review(*args, **opts, approval=preview["approval"])
        self.scan()
        return args, opts

    def test_correction_to_context_and_retention(self):
        original = "We chose red for left gate."
        reply = "That works well."
        replacement = "We chose blue for left gate."
        args, opts = self.select_context(original, reply)
        self.assertIn(b"red", self.send())
        # A separate approval of the same reply without the older context is independent.
        other = self.home, "story", "another topic", args[-1]
        approved.review(*other, approval=approved.review(*other)["approval"])
        self.append("We chose yellow for left gate.", 2, "/other")
        self.append("We chose red for left gate.", 3)
        self.assertIn(original, approved.prompt_note(self.home, self.event))
        preview = approved.review(*args, **opts)
        key = self.new_agent(replacement)
        self.assertFalse(approved.prompt_note(self.home, self.event))
        self.assertEqual(
            approved.recall(self.home, "story")["topics"], ["another topic"]
        )
        self.assertFalse(approved.recall(self.home, "story", query="red")["candidates"])
        raw = self.send()
        self.assertNotIn(b"red for", raw)
        self.assertNotIn(b"blue for", raw)
        self.assertFalse(approved.recall(self.remote, "story", "left gate")["record"])
        with self.assertRaises(corrections.Superseded) as exc:
            approved.review(*args, **opts, approval=preview["approval"])
        self.assertEqual(exc.exception.key, key)
        with self.assertRaises(corrections.Superseded):
            approved.review(self.home, "story", "left gate", "", keep=True, share=True)
        replacement_args = (*args[:3], key)
        card = approved.review(*replacement_args, retain=True)
        self.assertEqual(
            [s["quote"] for s in card["proposed"]["statements"]],
            [original, replacement],
        )
        self.assertNotIn("context", card["proposed"])
        approved.review(*replacement_args, retain=True, approval=card["approval"])
        self.scan()
        result = approved.recall(self.home, "story", "left gate")
        self.assertEqual(result["last_approved_change"]["kind"], "decision")
        self.assertFalse(approved.prompt_note(self.home, self.event))
        self.assertNotIn(b"blue for", self.send())

    def test_earlier_choice_already_replaced_by_selected_reply(self):
        self.select_context(
            "I prefer stone for left gate.", "I prefer wood for left gate."
        )
        self.assertIn("wood", approved.prompt_note(self.home, self.event))
        self.append("Forget my preference for left gate.", 3)
        self.assertFalse(approved.prompt_note(self.home, self.event))

    def test_receiving_machine_can_pause_just_the_received_context(self):
        self.select_context("I prefer stone for left gate.", "That works well.")
        self.send()
        self.assertIn("stone", approved.prompt_note(self.remote, self.event))
        log = self.remote / ".claude/projects/peer.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(
            json.dumps(
                {
                    "type": "user",
                    "cwd": "/story",
                    "timestamp": "2026-01-03T00:00:00Z",
                    "message": {"content": "Forget my preference for left gate."},
                }
            )
            + "\n"
        )
        ingest(self.remote, self.projects, self.remote)
        self.assertFalse(approved.recall(self.remote, "story", "left gate")["record"])
        self.assertFalse(approved.prompt_note(self.remote, self.event))
        self.assertIn("stone", approved.prompt_note(self.home, self.event))

    def test_boundaries(self):
        self.append("The left gate is still locked", 0)
        self.save()
        self.append("The left gate is not still locked", 1, "/other")
        self.append("The left gate is not still locked", 2)
        self.assertTrue(approved.prompt_note(self.home, self.event))
        self.append("We decided on stone for outer walls", 3)
        self.save()
        self.append("We decided on glass for inner walls", 4)
        self.append("We reversed the decision for outer walls", 5, "/other")
        self.append("Did we reverse the decision for outer walls?", 6)
        self.assertTrue(approved.prompt_note(self.home, self.event))

    def test_restatement_is_not_a_change(self):
        self.append("I prefer blue for morning walks", 0)
        self.save()
        self.append("I still prefer blue for morning walks.", 1)
        self.assertTrue(approved.prompt_note(self.home, self.event))
        self.append("Forget my preference for morning walks", 2)
        self.assertFalse(approved.prompt_note(self.home, self.event))

    def test_local_correction_of_received_approval(self):
        self.append("I prefer blue for morning walks", 0)
        self.save()
        self.send()
        log = self.remote / ".claude/projects/other.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(
            json.dumps(
                {
                    "type": "user",
                    "timestamp": "2026-03-02T00:00:00Z",
                    "cwd": "/story",
                    "message": {"content": "I prefer red for morning walks"},
                }
            )
            + "\n"
        )
        ingest(self.remote, self.projects, self.remote)
        with patch.object(Path, "home", return_value=self.remote):
            self.assertFalse(approved.prompt_note(self.remote, self.event))
            state = approved.recall(self.remote, "story", owner=True)
            args = (
                self.remote,
                "story",
                "left gate",
                state["paused"]["left gate"],
                True,
            )
            preview = approved.review(*args)
            approved.review(*args, approval=preview["approval"])
            ingest(self.remote, self.projects, self.remote)
            self.assertIn("prefer red", approved.prompt_note(self.remote, self.event))
            self.assertNotIn("prefer red", json.dumps(packet(self.remote, "Desktop")))
        self.assertIn("prefer blue", approved.prompt_note(self.home, self.event))

    def new_agent(self, text, month=2):
        path = self.home / f".codex/sessions/next-{month}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"type": "session_meta", "payload": {"cwd": "/story"}})
            + "\n"
            + json.dumps(
                {
                    "type": "response_item",
                    "timestamp": f"2026-{month:02d}-01T00:00:00Z",
                    "payload": {
                        "role": "user",
                        "type": "message",
                        "content": [{"type": "input_text", "text": text}],
                    },
                }
            )
            + "\n"
        )
        self.scan()
        return approved.recall(self.home, "story", owner=True)["paused"]["left gate"]

    def test_explicit_change_checks_previous_value(self):
        self.append("I prefer red for left gate.", 1)
        self.save()
        self.append("I no longer prefer blue for left gate.", 2)
        self.append("I changed my preference for left gate from blue to green.", 3)
        self.assertTrue(approved.prompt_note(self.home, self.event))
        key = self.new_agent("I changed my preference for left gate from red to green.")
        self.assertFalse(approved.prompt_note(self.home, self.event))
        self.assertNotIn(b"green", self.send())
        self.assertTrue(
            approved.review(self.home, "story", "left gate", key)["can_retain"]
        )

    def test_switch_only_requests_review(self):
        self.append("We chose red for left gate.", 1)
        self.save()
        self.append("We switched to red for left gate.", 2)
        self.append("We switched to blue for left gate?", 3)
        self.assertTrue(approved.prompt_note(self.home, self.event))
        key = self.new_agent("We switched to blue for left gate.")
        self.assertFalse(approved.prompt_note(self.home, self.event))
        self.assertFalse(
            approved.review(self.home, "story", "left gate", key)["can_retain"]
        )
        self.assertNotIn(b"blue", self.send())

    def test_named_withdrawal_blocks_old_preview(self):
        self.append("I prefer red for left gate.", 1)
        key = local_history.browse(self.home, "story")["rows"][0]["review_key"]
        self.append("I don’t want that anymore.", 2)
        args = self.home, "story", "left gate", key
        preview = approved.review(*args)
        self.append("I don’t want red for left gate anymore.", 3)
        with self.assertRaises(corrections.Superseded):
            approved.review(*args, approval=preview["approval"])

    def test_cross_session_review_and_pairing(self):
        self.append("We chose red for left gate.", 1)
        self.save()
        event = self.event | {"prompt": "When did the left gate decision last change?"}
        self.assertFalse(approved.prompt_note(self.home, event))
        key = self.new_agent("Actually, we chose blue for left gate.")
        args = self.home, "story", "left gate", key
        original = approved.review(*args)
        self.assertTrue(original["can_retain"])
        self.assertEqual(len(original["proposed"]["statements"]), 1)
        with self.assertRaises(ValueError):
            approved.review(*args, retain=True, approval=original["approval"])
        card = approved.review(*args, retain=True, automatic=True, share=True)
        self.assertNotIn(b"blue", self.send())
        self.assertFalse(approved.prompt_note(self.home, event))
        approved.review(
            *args, retain=True, automatic=True, share=True, approval=card["approval"]
        )
        self.scan()
        self.send()
        for h in (self.home, self.remote):
            result = approved.recall(h, "story", "left gate")
            past = approved.recall(h, "story", "left gate", as_of="2026-01-31")
            self.assertNotIn("blue", json.dumps(past))
            self.assertNotIn("last_approved_change", past)
            self.assertEqual(past["record"]["statements"][0]["agent"], "claude")
            self.assertFalse(
                approved.recall(h, "story", query="blue", as_of="2026-01-31")[
                    "candidates"
                ]
            )
            before = approved.prompt_note(
                h, self.event | {"prompt": "What about the left gate as of 2026-01-31?"}
            )
            self.assertIn("red", before)
            self.assertNotIn("blue", before)
            change = result["last_approved_change"]
            self.assertEqual(change["kind"], "decision")
            rows = result["record"]["statements"]
            self.assertEqual(rows[change["before_index"]]["agent"], "claude")
            self.assertEqual(rows[change["after_index"]]["agent"], "codex")
            self.assertIn("last_approved_change", approved.prompt_note(h, event))
        self.assertNotIn("blue", json.dumps(packet(self.remote, "Desktop")))
        bad = packet(self.home, "Laptop")
        bad["shared"]["story"]["topics"]["left gate"]["statements"][1]["quote"] = (
            "We chose blue for outer walls."
        )
        with self.assertRaises(ValueError):
            accept(self.remote, "Desktop", json.dumps(bad).encode())
        remove = (self.home, "story", "left gate", "")
        card = approved.review(*remove)
        approved.review(*remove, approval=card["approval"])
        self.send()
        self.assertFalse(approved.prompt_note(self.remote, event))

    def test_no_retention_of_withdrawal(self):
        self.append("I prefer blue for left gate.", 1)
        self.save(share=False)
        key = self.new_agent("Forget my preference for left gate.")
        with self.assertRaises(ValueError):
            approved.review(self.home, "story", "left gate", key, retain=True)

    def test_replacement_does_not_share_old_value(self):
        self.append("My left gate preference is red.", 1)
        self.save(share=False)
        self.append("I prefer red for left gate.", 2)
        self.assertTrue(approved.prompt_note(self.home, self.event))
        key = self.new_agent("I prefer blue for left gate.")
        self.save(key)
        raw = self.send()
        self.assertIn(b"blue", raw)
        self.assertNotIn(b"red.", raw)
        self.assertNotIn(
            "last_approved_change", approved.recall(self.remote, "story", "left gate")
        )

    def test_retained_history_across_agents(self):
        topic = self.home, "story", "left gate"
        colors = ["red", "blue", "green", "purple"]
        self.append("We chose red for left gate.", 1)
        self.save()
        for month, color in enumerate(colors[1:], 2):
            key = self.new_agent(f"We chose {color} for left gate.", month)
            self.send()
            self.assertFalse(
                approved.recall(self.remote, *topic[1:], as_of="2026-01-31")["record"]
            )
            args = *topic, key
            narrow = approved.review(*args, retain=True, share=True, automatic=True)
            self.assertEqual(len(narrow["proposed"]["statements"]), 2)
            self.assertEqual(narrow["can_retain_history"], month > 2)
            with self.assertRaises(ValueError):
                approved.review(*args, retain=True, retain_history=True)
            if month > 2:
                with self.assertRaises(ValueError):
                    approved.review(
                        *args,
                        retain_history=True,
                        share=True,
                        automatic=True,
                        approval=narrow["approval"],
                    )
            else:
                with self.assertRaises(ValueError):
                    approved.review(*args, retain_history=True)
            options = {
                "retain": month == 2,
                "retain_history": month > 2,
                "share": True,
                "automatic": True,
            }
            card = approved.review(*args, **options)
            self.assertEqual(len(card["proposed"]["statements"]), month)
            approved.review(*args, **options, approval=card["approval"])
            self.send()
        for home in (self.home, self.remote):
            for i, color in enumerate(colors, 1):
                day = f"2026-{i:02d}-15"
                result = approved.recall(home, *topic[1:], as_of=day)
                rows = result["record"]["statements"]
                self.assertEqual(len(rows), i)
                self.assertIn(color, rows[-1]["quote"])
                if i > 1:
                    change = result["last_approved_change"]
                    self.assertEqual(
                        (change["before_index"], change["after_index"]), (i - 2, i - 1)
                    )
                note = approved.prompt_note(
                    home,
                    self.event | {"prompt": f"What about the left gate as of {day}?"},
                )
                self.assertIn(color, note)
                for future in colors[i:]:
                    self.assertNotIn(future, note)
        self.assertFalse(packet(self.remote, "Desktop")["shared"])
        for edit in ("subject", "time", "repeat"):
            bad = packet(self.home, "Laptop")
            rows = bad["shared"]["story"]["topics"]["left gate"]["statements"]
            if edit == "subject":
                rows[1]["quote"] = "We chose blue for outer walls."
            elif edit == "time":
                rows[1]["timestamp"] = rows[2]["timestamp"]
            else:
                rows[3]["session"] = rows[1]["session"]
            with self.assertRaises(ValueError):
                accept(self.remote, "Desktop", json.dumps(bad).encode())
        remove = *topic, ""
        approved.review(*remove, approval=approved.review(*remove)["approval"])
        self.send()
        self.assertFalse(
            approved.recall(self.remote, *topic[1:], as_of="2026-02-15")["record"]
        )

    def test_cross_project_discovery_respects_pauses_and_time(self):
        from tape.discovery_map import find

        self.append("We chose red for left gate.", 1)
        self.save()
        self.send()
        for home in (self.home, self.remote):
            (lead,) = find(home, "Where is the red gate as of 2026-01-02?")["leads"]
            self.assertEqual(
                lead,
                {
                    "tool": "approved_recall",
                    "arguments": {
                        "scope": "story",
                        "topic": "left gate",
                        "as_of": "2026-01-02",
                    },
                },
            )
            self.assertNotIn("red", str(lead))
            self.assertFalse(find(home, "gate", scope="other")["leads"])
            self.assertFalse(find(home, "gate", as_of="2026-01-01")["leads"])
        self.new_agent("We chose blue for left gate.")
        self.send()
        for home in (self.home, self.remote):
            self.assertFalse(find(home)["leads"])
            self.assertFalse(find(home, "red as of 2026-01-02")["leads"])

    def test_refresh_rechecks_paused_topics_at_old_cutoffs(self):
        from tape.record_pages import fingerprint

        self.append("We chose red for left gate.", 1)
        self.save()
        self.send()
        args = {"scope": "story", "as_of": "2026-01-02", "records": True}
        for home in (self.home, self.remote):
            info = approved.recall(home, **args, fingerprints=True)
            self.assertNotIn("left gate", str(info))
            self.assertEqual(
                [fingerprint(row) for row in approved.recall(home, **args)["records"]],
                info["fingerprints"],
            )
            self.assertEqual(info["total"], 1)
        self.new_agent("We chose blue for left gate.")
        self.send()
        for home in (self.home, self.remote):
            info = approved.recall(home, **args, fingerprints=True)
            self.assertEqual(info["fingerprints"], [])
            self.assertNotIn("peer_snapshot", info)
