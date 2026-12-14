import json
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from tape.deck import server, snapshot
from tape.local_history import browse, coverage
from tape.machines import packet, views
from tape.studio import ingest


class LocalHistory(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.projects = {"game": "/game", "music": "/music"}
        (self.home / "projects.json").write_text(json.dumps(self.projects))
        self.log = self.home / ".claude/projects/a.jsonl"
        self.log.parent.mkdir(parents=True)
        self.codex = self.home / ".codex/sessions/b.jsonl"
        self.codex.parent.mkdir(parents=True)
        t = "2026-10-01T00:00:00Z"

        def msg(text, cwd="/game", **extra):
            return dict(
                type="user", cwd=cwd, timestamp=t, message={"content": text}, **extra
            )

        rows = [
            msg("I tried the bridge and it failed"),
            msg("Never repeat this", "/music"),
            msg("my password is gray"),
            msg("Side", isSidechain=True),
            msg("Tool", toolUseResult={"a": 2}),
            msg("Parent", "/game/sub"),
        ]
        self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.codex.write_text(
            json.dumps({"type": "session_meta", "payload": {"cwd": "/game"}})
            + "\n"
            + json.dumps(
                {
                    "type": "response_item",
                    "timestamp": t,
                    "payload": {
                        "role": "user",
                        "content": [{"type": "input_text", "text": "Which bridge?"}],
                    },
                }
            )
            + "\n"
        )
        self.scan()

    def scan(self):
        result = ingest(self.home, self.projects, self.home)
        self.assertEqual(result["errors"], 0)
        self.assertFalse(any(result["added"].values()))

    def test_counts_and_recheck(self):
        for _ in range(2):
            self.scan()
            self.assertEqual(
                coverage(self.home)["game"], {"sessions": 2, "messages": 3}
            )
        data = snapshot(views(self.home, "Laptop"))
        self.assertFalse(data["events"])
        self.assertEqual(data["projects"][0]["local_history"]["sessions"], 2)
        self.assertNotIn(
            "bridge", json.dumps(data) + (self.home / "cursor.json").read_text()
        )
        self.assertEqual(
            packet(self.home, "Laptop")["reports"], {"game": [], "music": []}
        )
        hit = browse(self.home, "game", "Bridge", user=self.home)
        self.assertEqual((hit["hidden"], hit["total"]), (1, 2))
        self.assertEqual({r["source"]["turn"] for r in hit["rows"]}, {0, 1})
        self.assertNotIn("gray", json.dumps(browse(self.home, "game", user=self.home)))
        self.log.write_text(self.log.read_text().replace("/game", "/music"))
        self.codex.unlink()
        stale = browse(self.home, "game", user=self.home)
        self.assertEqual((stale["unavailable"], stale["total"]), (2, 0))
        self.scan()
        self.assertNotIn("game", coverage(self.home))

    def test_cross_project_discovery(self):
        from tape.local_history import through_message
        from tape.private_search import browse

        def find(**opts):
            return browse(self.home, user=self.home, **opts)

        self.assertEqual(find()["total"], 3)
        self.assertEqual(find(query="bridge")["total"], 2)
        self.assertEqual(find(query="bridge as of 2026-09-30")["total"], 0)
        self.assertEqual(find(query="bridge", cue="failure")["total"], 1)
        with self.assertRaises(ValueError):
            find(query="bridge as of 2026-10-01", as_of="2026-10-02")
        with self.log.open("a") as f:
            for i, (scope, text) in enumerate(
                [
                    ("music", "Compare the cello"),
                    ("game", "That looks worse."),
                    ("game", "Try the harbor"),
                    ("game", "That looks worse."),
                    ("game", "my password is blue"),
                    ("game", "That looks worse."),
                ]
            ):
                f.write(
                    json.dumps(
                        {
                            "type": "user",
                            "cwd": "/" + scope,
                            "timestamp": f"2026-10-02T00:00:0{i}Z",
                            "message": {"content": text},
                        }
                    )
                    + "\n"
                )
        self.assertEqual(find(query="cello", cue="regression")["total"], 0)
        hits = find(query="harbor", cue="regression")
        self.assertEqual(hits["total"], 1)
        hit = hits["rows"][0]
        self.assertEqual(hit["scope"], "game")
        self.assertEqual(hit["prior_user"][-1]["quote"], "Try the harbor")
        self.assertEqual(
            find(query="harbor", cue="regression", as_of="2026-10-02T00:00:02Z")[
                "total"
            ],
            0,
        )
        for hit in find()["rows"]:
            rows = through_message(
                self.home,
                hit["scope"],
                hit["source"]["session"],
                hit["review_key"],
                user=self.home,
            )["rows"]
            self.assertEqual(rows[-1]["quote"], hit["quote"])
        (self.home / "projects.json").write_text(json.dumps({"music": "/music"}))
        self.assertEqual(find()["projects"], 1)
        self.assertEqual(find(query="bridge")["total"], 0)

    def test_related_earlier_sessions(self):
        from tape.private_search import browse as search

        def write(name, stamp, quote, scope="/game"):
            with (self.log.parent / name).open("a") as out:
                print(
                    json.dumps(
                        {
                            "type": "user",
                            "cwd": scope,
                            "timestamp": f"2026-10-{stamp:02}T00:00:00Z",
                            "message": {"content": quote},
                        }
                    ),
                    file=out,
                )

        write("a.jsonl", 2, "The harbor flood gate broke")
        write("a.jsonl", 3, "The harbor gate broke")
        write("other.jsonl", 2, "The harbor gate", "/music")
        write("other.jsonl", 3, "my password for harbor gate")
        write("other.jsonl", 5, "Same time harbor gate")
        write("other.jsonl", 6, "Future harbor gate")
        write("question.jsonl", 4, "same session harbor gate")
        write("question.jsonl", 5, "What happened to the gate by the harbor yesterday?")
        self.scan()

        def ask(**options):
            return search(self.home, "yesterday", user=self.home, **options)["rows"][0]

        self.assertNotIn("earlier_sessions", ask())
        with self.assertRaises(ValueError):
            ask(earlier=1)
        for date in ("", "2026-10-05"):
            hit = ask(earlier=True, as_of=date)
            (match,) = hit["earlier_sessions"]
            self.assertEqual(match["quote"], "The harbor gate broke")
            self.assertEqual(match["shared"], ["gate", "harbor"])
            self.assertNotIn("earlier_sessions", match)
            self.assertNotIn("prior_user", match)

        for mode in ("text", "recent"):
            matches = ask(earlier=True, earlier_mode=mode)["earlier_sessions"]
            quotes = [r["quote"] for r in matches]
            self.assertEqual(
                quotes[:2], ["The harbor gate broke", "The harbor flood gate broke"]
            )
            self.assertEqual(len(quotes), 2 if mode == "text" else 3)
            self.assertNotIn("password", str(matches))
            self.assertNotIn("same session", str(matches))
        with self.assertRaises(ValueError):
            ask(earlier=True, earlier_mode="other")

    def test_owner_only(self):
        with (
            patch.object(Path, "home", return_value=self.home),
            server(views(self.home, "Laptop")) as http,
        ):
            t = Thread(target=http.serve_forever, args=(0.01,))
            t.start()

            def post(auth=True, cross=False, exact=False, **extra):
                conn = HTTPConnection(*http.server_address, timeout=3)
                try:
                    conn.request(
                        "POST",
                        "/local-search" if cross else "/local-history",
                        json.dumps(
                            extra
                            if exact
                            else {
                                "query": "",
                                "offset": 0,
                                **(
                                    {"as_of": "", "cue": ""}
                                    if cross
                                    else {"scope": "game"}
                                ),
                                **extra,
                            }
                        ),
                        {"Authorization": "Bearer " + http.key} if auth else {},
                    )
                    res = conn.getresponse()
                    self.assertEqual(res.getheader("Cache-Control"), "no-store")
                    return res.status, res.read()
                finally:
                    conn.close()

            try:
                mode = {
                    "cross": True,
                    "earlier": False,
                    "earlier_mode": "overlap",
                    "unassigned": True,
                }
                self.assertEqual(post(False, **mode)[0], 403)
                self.assertEqual(post(**mode)[0], 200)
                self.assertEqual(post(**(mode | {"unassigned": "yes"}))[0], 400)
                self.assertEqual(post(False, cross=True)[0], 403)
                self.assertEqual(post(cross=True, user="/")[0], 400)
                self.assertEqual(post(cross=True, cue="unknown")[0], 400)
                status, body = post(cross=True)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["projects"], 2)
                self.assertNotIn(b"password", body)
                self.assertEqual(post(False)[0], 403)
                self.assertEqual(post(user="/")[0], 400)
                self.assertEqual(post(scope="../other")[0], 400)
                status, body = post()
                self.assertEqual(status, 200)
                self.assertIn(b"bridge", body)
                self.assertNotIn(b"Never repeat", body)
                hit = json.loads(post(cross=True, query="bridge", cue="failure")[1])[
                    "rows"
                ][0]
                args = {
                    "scope": "game",
                    "key": hit["review_key"],
                    "session": hit["source"]["session"],
                    "exact": True,
                }
                self.assertEqual(post(**(args | {"session": "a" * 64}))[0], 400)
                self.assertEqual(post(**(args | {"session": "../unsafe"}))[0], 400)
                self.assertEqual(post(False, **args)[0], 403)
                self.assertEqual(post(**(args | {"scope": "music"}))[0], 400)
                self.assertEqual(post(**(args | {"key": None}))[0], 400)
                self.assertEqual(post(**args, as_of="2026-10-01")[0], 400)
                status, body = post(**args)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["rows"][0]["quote"], hit["quote"])
                self.assertNotIn(b"Never repeat", body)
                duplicate = self.log.parent / "sub" / self.log.name
                duplicate.parent.mkdir()
                duplicate.write_bytes(self.log.read_bytes())
                self.scan()
                self.assertEqual(post(**args)[0], 400)
                duplicate.unlink()
                self.log.write_text(self.log.read_text().replace("failed", "worked"))
                self.assertEqual(post(**args)[0], 400)
                http.sources = list(http.sources)
                self.assertEqual(post(**args)[0], 404)
            finally:
                http.shutdown()
                t.join()

    def test_dialogue(self):
        stamp = "2026-12-01T00:00:01Z"

        def answer(text, stop="end_turn", cwd="/game"):
            return {
                "type": "assistant",
                "cwd": cwd,
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "private reasoning"},
                        {"type": "text", "text": text},
                    ],
                    "stop_reason": stop,
                },
                "timestamp": stamp,
            }

        with self.log.open("a") as f:
            for r in [
                answer("Tool draft", "tool_use"),
                answer("Check a different bridge."),
                {
                    "type": "user",
                    "cwd": "/game",
                    "timestamp": stamp,
                    "message": {"content": "Actually the river froze."},
                },
                answer("other area", cwd="/music"),
                answer("Later exchange."),
            ]:
                f.write(json.dumps(r) + "\n")
        with self.codex.open("a") as f:
            for phase in ["commentary", "final_answer"]:
                f.write(
                    json.dumps(
                        {
                            "timestamp": stamp,
                            "type": "response_item",
                            "payload": {
                                "type": "message",
                                "role": "assistant",
                                "phase": phase,
                                "content": [{"type": "output_text", "text": phase}],
                            },
                        }
                    )
                    + "\n"
                )
        self.scan()
        result = browse(self.home, "game", "river", user=self.home, dialogue=True)
        self.assertEqual(
            [r["quote"] for r in result["rows"][0]["neighbors"]],
            ["Check a different bridge."],
        )
        self.assertEqual(result["rows"][0]["label"], "correction")
        all_text = json.dumps(browse(self.home, "game", user=self.home, dialogue=True))
        for term in (
            "other area",
            "private reasoning",
            "Tool draft",
            "commentary",
            "gray",
        ):
            self.assertNotIn(term, all_text)
        self.assertIn("final_answer", all_text)
        self.assertNotIn(
            "final_answer", json.dumps(browse(self.home, "game", user=self.home))
        )
        self.assertNotIn("river", (self.home / "cursor.json").read_text())

    def test_review_counts_and_caption_boundaries(self):
        stamp = "2026-12-01T00:00:01Z"

        def claude(text, **extra):
            return {
                "type": "user",
                "timestamp": stamp,
                "cwd": "/game",
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "image", "source": "bytes-not-for-output"},
                        {"type": "text", "text": text},
                    ],
                },
                **extra,
            }

        rows = [
            claude("Did it improve? It still happens at night."),
            claude("A photo"),
            claude("password: private"),
            claude("better", isSidechain=True),
            claude("better", toolUseResult={"result": 1}),
            claude("better", isMeta=True),
            claude("Outside", cwd="/music"),
        ]
        rows[-1]["message"]["content"].append({"type": "tool_result"})
        with self.log.open("a") as f:
            for row in rows:
                print(json.dumps(row), file=f)
        codex = {
            "type": "response_item",
            "timestamp": stamp,
            "payload": {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "This looks great."},
                    {"type": "input_image", "image_url": "private-image"},
                ],
            },
        }
        with self.codex.open("a") as f:
            print(json.dumps(codex), file=f)
        for _ in range(2):
            self.scan()
            self.assertEqual(coverage(self.home, review=True)["game"]["review"], 4)
        data = browse(self.home, "game", review=True, dialogue=True, user=self.home)
        self.assertEqual(data["total"], 4)
        self.assertEqual(
            sorted(x["label"] for x in data["rows"]),
            ["attachment", "failure", "feedback", "feedback"],
        )
        self.assertEqual(sum(x.get("images", 0) for x in data["rows"]), 3)
        self.assertNotIn("private", json.dumps(data))
        self.assertNotIn("bytes-not-for-output", json.dumps(data))
        self.assertNotIn("night", (self.home / "cursor.json").read_text())
        self.assertNotIn("review", json.dumps(packet(self.home, "Laptop")))
        self.log.unlink()
        self.scan()
        self.assertEqual(coverage(self.home, review=True)["game"]["review"], 1)
        with self.assertRaises(ValueError):
            browse(self.home, "game", review="true", user=self.home)

    def test_requests_do_not_become_feedback(self):
        from tape.local_history import feedback

        for text in [
            "Can we make it faster?",
            "Please make this better.",
            "Would it be fixed",
            "Is that better?",
        ]:
            self.assertFalse(feedback(text))
        for text in [
            "How is it today? I noticed a change.",
            "It still comes back.",
            "The crossing feels much worse.",
            "The room sounds great.",
        ]:
            self.assertTrue(feedback(text))

    def test_exact_citations_rechecked_without_relaxing_privacy(self):
        from hashlib import sha256

        from tape.bench_evidence import write

        digest = lambda b: sha256(b).hexdigest()
        lines = self.log.read_bytes().splitlines(keepends=True)
        ref = {
            "agent": "claude",
            "session": digest(b"a"),
            "speaker": "user",
            "line": 1,
            "sha256": digest(lines[0]),
        }
        source = {
            "a": ref,
            "hidden": ref | {"line": 3, "sha256": digest(lines[2])},
            "sdk": {"sdk": "abcdeff" * 5 + "12345"},
        }
        card = {
            "id": "river",
            "device": "Reader",
            "controller": "LCD",
            "topic": "movement",
            "sdk_commit": source["sdk"]["sdk"],
            "sdk_link": "base",
            "observation": "a trial",
            "limits": "unverified",
            "feedback": "failed",
            "sources": ["a", "sdk"],
        }
        data = {
            "aliases": {"device": {"Reader": ["bridge"]}},
            "findings": [
                card,
                card | {"id": "second"},
                card | {"id": "secret", "sources": ["hidden", "sdk"]},
            ],
            "sources": source,
        }
        path = self.home / "bench.cart"
        write(path, data)
        cfg = self.home / "bench.json"

        def install(scopes):
            cfg.write_text(
                json.dumps({"workspaces": scopes, "sha256": digest(path.read_bytes())})
            )

        def read(q=""):
            return browse(
                self.home, "game", q, user=self.home, dialogue=True, cited=True
            )

        install(["/music"])
        self.assertEqual(read()["total"], 0)
        install(["/game"])
        for q in ("abcdeff", "Reader", "river", "movement"):
            rows = read(q)["rows"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(
                [c["id"] for c in rows[0]["cited_by"]], ["river", "second"]
            )
            self.assertEqual(rows[0]["mentions"], {"device": ["Reader"]})
            self.assertNotIn("line_digest", json.dumps(rows))

        def ranked(query):
            return browse(
                self.home,
                "game",
                query,
                user=self.home,
                dialogue=True,
                ranking="linked",
            )["rows"]

        self.assertFalse(ranked("Was movement tested on Reader QP7474?"))
        self.assertFalse(ranked("Was movement tested on Reader LCD?"))
        matches = ranked("movement")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["via_finding"], ["river", "second"])
        self.assertNotIn("gray", str(matches))
        self.assertEqual(len(ranked("Did the Reader bridge fail during movement?")), 2)
        self.assertEqual(read("secret")["total"], 0)
        self.assertEqual(read("abcde")["total"], 0)
        self.log.write_bytes(self.log.read_bytes().replace(b"the bridge", b"a bridge"))
        self.assertEqual(read()["total"], 0)
        self.assertFalse(ranked("movement"))
        self.assertEqual(
            browse(self.home, "game", "Reader", user=self.home)["total"], 2
        )
        path.write_bytes(b"corrupt")
        self.assertFalse(read()["has_archive"])

    def test_previous_citation_is_context_only(self):
        from tape.review_links import previous_citation

        card = {
            "device": "Reader",
            "controller": "LCD",
            "id": "test",
            "citation": "abc",
            "sdk_commit": None,
        }
        a = {
            "source": {"turn": 0, "timestamp": 1},
            "speaker": "user",
            "cited_by": [card],
        }
        b = {
            "source": {"turn": 2, "timestamp": 301},
            "speaker": "user",
            "label": "feedback",
        }
        turns = [(1, a), (1, {"speaker": "assistant"}), (1, b)]
        self.assertEqual(previous_citation(turns, 2)["line"], 1)
        self.assertNotIn("cited_by", b)
        for middle in [
            (2, a),
            (1, None),
            (1, a | {"cited_by": []}),
            (1, a | {"cited_by": [card, card]}),
        ]:
            self.assertIsNone(previous_citation([(1, a), middle, (1, b)], 2))
        for change in [
            {"mentions": {"device": ["Other"]}},
            {"mentions": {"revision": ["abcd123"]}},
            {"source": {"timestamp": 302}},
            {"label": None},
        ]:
            self.assertIsNone(previous_citation([(1, a), (1, b | change)], 1))

    def test_priority_queue_without_archive(self):
        sample = json.loads(self.log.read_text().splitlines()[0])
        with self.log.open("a") as f:
            for text in [
                "I noticed it got better but the sound was worse.",
                "Can we make it better?",
                "my password failed",
                "It looks better.",
            ]:
                sample["message"]["content"] = text
                f.write(json.dumps(sample) + "\n")
        self.scan()

        def find(**kw):
            return browse(self.home, "game", user=self.home, **kw)

        hits = find(dialogue=True, prioritize=True)
        self.assertFalse(hits["has_archive"])
        self.assertEqual(hits["total"], 3)
        self.assertIn("multiple outcome cues", hits["rows"][0]["review_reasons"])
        self.assertEqual(
            [r["quote"] for r in hits["rows"] if "password" in r["quote"]], []
        )
        self.assertTrue(all(r["speaker"] == "user" for r in hits["rows"]))
        self.assertTrue(
            all("review_reasons" not in r for r in find(dialogue=True)["rows"])
        )
        for args in [
            {"prioritize": 1, "dialogue": True},
            {"prioritize": True},
            {"dialogue": True, "prioritize": True, "selected": "key"},
        ]:
            with self.assertRaises(ValueError):
                find(**args)

    def test_ranked_review(self):
        def find(q, **opts):
            return browse(self.home, "game", q, user=self.home, dialogue=True, **opts)

        q = "Did any attempts to cross the bridge fail?"
        self.assertFalse(find(q)["rows"])
        for mode in ("turn", "pair"):
            hits = find(q, ranking=mode)
            self.assertEqual(hits["total"], 2)
            self.assertEqual(
                {r["source"]["agent"] for r in hits["rows"]}, {"claude", "codex"}
            )
            self.assertTrue(all(r["review_key"] for r in hits["rows"]))
            self.assertEqual(find(q, ranking=mode, offset=1)["rows"], hits["rows"][1:])
            self.assertFalse(find("password gray repeat", ranking=mode)["rows"])
            self.assertFalse(find("how did we", ranking=mode)["rows"])
            with self.assertRaises(ValueError):
                find(q, ranking=mode, prioritize=True)
            with self.assertRaises(ValueError):
                find(q, ranking=mode, selected=hits["rows"][0]["review_key"])
        with self.assertRaises(ValueError):
            find(q, ranking="unknown")
        self.assertNotIn("bridge", str(packet(self.home, "Laptop")))
        self.log.unlink()
        self.assertEqual(find(q, ranking="turn")["total"], 1)

    def test_find_short_feedback_before_approval(self):
        from tape import approved

        sample = json.loads(self.log.read_text().splitlines()[0])

        def write(*quotes):
            self.log.write_text(
                "".join(
                    json.dumps(sample | {"message": {"content": quote}}) + "\n"
                    for quote in quotes
                )
            )
            self.scan()

        def lookup(mode="cues"):
            return browse(
                self.home,
                "game",
                "Which suitcase?",
                dialogue=True,
                user=self.home,
                ranking=mode,
            )["rows"]

        write("Which suitcase should we take?", "I prefer the smaller one.")
        self.assertEqual(lookup("turn")[0]["quote"], "Which suitcase should we take?")
        (hit,) = lookup()
        self.assertEqual(hit["quote"], "I prefer the smaller one.")
        self.assertEqual([r["source"]["turn"] for r in hit["prior_user"]], [0])
        self.assertFalse(hit.get("cited_by"))
        with patch.object(Path, "home", return_value=self.home):
            preview = approved.review(
                self.home, "game", "packing choices", hit["review_key"], False
            )
        self.assertEqual(
            [s["quote"] for s in preview["proposed"]["statements"]], [hit["quote"]]
        )
        self.assertNotIn("suitcase", str(preview))
        self.assertNotIn("smaller", str(packet(self.home, "Laptop")))
        args = self.home, "game", "packing choices", hit["review_key"]
        option = {"context_key": hit["prior_user"][0]["review_key"]}
        with patch.object(Path, "home", return_value=self.home):
            with self.assertRaises(ValueError):
                approved.review(*args, context_key=hit["review_key"])
            with self.assertRaises(ValueError):
                approved.review(*args, **option, approval=preview["approval"])
            card = approved.review(*args, **option)
            record = card["proposed"]
            self.assertEqual(record["context"]["line"], 1)
            self.assertEqual(record["statements"][0]["line"], 2)
            self.assertFalse(card["can_retain"])
            from tape.paired_topics import _validate

            for fields in (
                {"line": 2},
                {"session": "c" * 64},
                {"agent": "codex"},
                {"timestamp": record["context"]["timestamp"] - 901},
                {"quote": "my password is gray"},
            ):
                with self.subTest(fields=fields), self.assertRaises(ValueError):
                    _validate(
                        "packing choices",
                        record | {"context": record["context"] | fields},
                    )
            write("Which backpack should we take?", hit["quote"])
            with self.assertRaises(ValueError):
                approved.review(*args, **option, approval=card["approval"])
            write("Which suitcase should we take?", hit["quote"])
            approved.review(*args, **option, approval=card["approval"])
            (found,) = approved.recall(self.home, "game", query="suitcase")[
                "candidates"
            ]
            self.assertEqual(found["record"], record)
            self.assertNotIn("last_approved_change", found)
            self.assertNotIn("suitcase", str(packet(self.home, "Laptop")))
        write(
            "Which suitcase should we take?",
            "my password is gray",
            "I prefer the smaller one.",
        )
        self.assertFalse(lookup())
        with self.assertRaises(ValueError):
            browse(self.home, "game", "suitcase", ranking="cues", user=self.home)

    def test_context_limits(self):
        from tape.feedback_queue import context_before

        def message(index, t, segment=1, session="a"):
            return segment, {
                "quote": str(index),
                "source": {
                    "turn": index,
                    "session": session,
                    "agent": "claude",
                    "timestamp": t,
                },
            }

        rows = [message(i, i) for i in range(5)]
        cases = [
            message(5, 905),
            message(6, 906, segment=2),
            message(7, 907, session="b"),
            message(8, 906, session="b"),
            (1, None),
            message(9, 908, session="b"),
        ]
        ctx = context_before(rows + cases)
        self.assertEqual([r["quote"] for r in ctx[4]], ["1", "2", "3"])
        self.assertFalse(set(ctx) & set(range(5, 10)))

    def test_rank_through_reply(self):
        from tape import approved

        msg = json.loads(self.log.read_text().splitlines()[0])
        reply = msg | {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "Check the suspension cables."}],
            },
        }

        def write(*rows):
            self.log.write_text("".join(json.dumps(row) + "\n" for row in (msg, *rows)))
            self.scan()

        def results(mode="cue_reply", **opts):
            return browse(
                self.home,
                "game",
                "suspension",
                ranking=mode,
                dialogue=True,
                user=self.home,
                **opts,
            )["rows"]

        reaction = msg | {"message": {"content": "That made it worse"}}
        write(reply, reaction, reply)
        for mode in ("preceding", "cue_preceding"):
            (hit,) = results(mode)
            self.assertEqual(hit["quote"], "That made it worse")
            self.assertEqual(hit["preceding_turn"], 1)
            self.assertNotIn("reply_turn", hit)
            self.assertTrue(hit["reply_only"])
            with patch.object(Path, "home", return_value=self.home):
                card = approved.review(
                    self.home, "game", "bridge crossing", hit["review_key"]
                )
                self.assertNotIn("suspension", str(card))
        for mode in ("adjacent", "cue_adjacent"):
            hits = results(mode)
            reaction_hit = next(r for r in hits if r["source"]["turn"] == 2)
            self.assertEqual(reaction_hit["preceding_turn"], 1)
            self.assertEqual(reaction_hit["reply_turn"], 3)
        for stamp in ("2026-10-01T00:15:01Z", "2026-09-30T23:59:59Z"):
            write(reply, reaction | {"timestamp": stamp})
            self.assertFalse(results("preceding"))
        write(reply, msg | {"message": {"content": "my password is gray"}}, reaction)
        self.assertFalse(results("preceding"))
        write(reply | {"cwd": "/music"}, reaction)
        self.assertFalse(results("preceding"))
        write(reply)
        for mode in ("turn", "cues"):
            self.assertFalse(results(mode))
        for mode in ("reply", "cue_reply"):
            (hit,) = results(mode)
            self.assertTrue(hit["reply_only"])
            self.assertEqual(hit["reply_turn"], 1)
            self.assertEqual(hit["speaker"], "user")
            with patch.object(Path, "home", return_value=self.home):
                card = approved.review(
                    self.home, "game", "bridge crossing", hit["review_key"]
                )
                self.assertNotIn("suspension", str(card))
        for row in (
            reply | {"timestamp": "2026-10-01T00:15:01Z"},
            reply | {"timestamp": "2026-09-30T23:59:59Z"},
            reply | {"cwd": "/music"},
        ):
            write(row)
            self.assertFalse(results())
        write(msg | {"message": {"content": "my password is gray"}}, reply)
        self.assertFalse(results())
        write(
            reply
            | {
                "message": reply["message"]
                | {
                    "content": [
                        {
                            "type": "text",
                            "text": "Check the suspension cables.\n" + "a" * 1300,
                        }
                    ]
                }
            }
        )
        self.assertFalse(results(excerpts=True))
        with self.assertRaises(ValueError):
            browse(self.home, "game", "suspension", ranking="reply", user=self.home)

    def test_short_history_listing(self):
        from tape.commit_context import BeforeListing

        msg = json.loads(self.log.read_text().splitlines()[0])
        command = "git log -2 --oneline"
        output = "abcdef12 hidden-subject\n12344321 other-subject"
        cmd = msg | {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "history",
                        "name": "Bash",
                        "input": {"command": command},
                    }
                ],
            },
        }
        out = msg | {
            "timestamp": "2026-10-01T00:00:10Z",
            "message": {"content": [{"type": "tool_result", "tool_use_id": "history"}]},
            "toolUseResult": {"stdout": output},
        }

        def search(*rows, q="", mode="before_listing"):
            self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
            self.scan()
            return browse(
                self.home, "game", q, dialogue=True, ranking=mode, user=self.home
            )["rows"]

        for q in ("", "abcdef1", "abcdef12" + "0" * 32):
            (hit,) = search(msg, cmd, out, q=q)
            self.assertEqual(
                hit["before_listing"],
                {"reported": "abcdef12", "line": 3, "listed": 2, "seconds": 10},
            )
            for term in [
                "12344321",
                "hidden-subject",
                "other-subject",
                "before_commit",
                command,
            ]:
                self.assertNotIn(term, str(hit))
        self.assertFalse(search(msg, cmd, out, q="12344321"))
        self.assertFalse(search(msg, cmd, out, mode="before_commit"))
        self.assertFalse(search(msg, out))
        self.assertFalse(search(msg, msg | {"cwd": "/other"}, cmd, out))
        self.assertFalse(
            search(
                msg, msg | {"message": {"content": "my password is hidden"}}, cmd, out
            )
        )
        self.assertFalse(search(msg, cmd, out | {"timestamp": "2026-10-01T00:05:01Z"}))
        for bad in [
            "",
            output + "\n...\n87654321 branch",
            output + "\n" + output,
            "\n".join(f"abcdef{i} hidden" for i in range(6)),
            output + " " * 262145,
        ]:
            self.assertEqual(BeforeListing.scan_pair(command, bad), (None,))
        for bad in [
            "git log --stat",
            command + "; " + command,
            command + "; git commit",
        ]:
            self.assertEqual(BeforeListing.scan_pair(bad, output), (None,))
        self.assertFalse(
            search(msg, cmd, out | {"toolUseResult": {"stdout": "failed"}}, cmd, out)
        )

    def test_before_reported_commit(self):
        from tape import approved

        msg = json.loads(self.log.read_text().splitlines()[0])
        cmd = msg | {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "one",
                        "name": "Bash",
                        "input": {"command": "git commit -m private-command"},
                    }
                ],
            },
        }
        out = msg | {
            "timestamp": "2026-10-01T00:05:00Z",
            "message": {"content": [{"type": "tool_result", "tool_use_id": "one"}]},
            "toolUseResult": {"stdout": "[private-branch abcdef12] private-subject"},
        }

        def search(*rows, q="What did I say before ABCDEF1?"):
            self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
            self.scan()
            return browse(
                self.home,
                "game",
                q,
                dialogue=True,
                ranking="before_commit",
                user=self.home,
            )["rows"]

        (hit,) = search(msg, cmd, out, msg)
        self.assertEqual(
            hit["before_commit"], {"reported": "abcdef12", "line": 3, "seconds": 300}
        )
        self.assertNotIn("private-", str(hit))
        reaction = msg | {"message": {"content": "That looks worse."}}
        second = out | {"toolUseResult": {"stdout": "[branch 111abcd] private-subject"}}
        later = msg | {
            "timestamp": out["timestamp"],
            "message": {"content": "Continue."},
        }
        discovered = search(
            reaction,
            cmd,
            out,
            later,
            cmd | {"timestamp": out["timestamp"]},
            second,
            q="",
        )
        self.assertEqual(
            [r["before_commit"]["reported"] for r in discovered],
            ["abcdef12", "111abcd"],
        )
        self.assertIn("feedback wording", discovered[0]["review_reasons"])
        self.assertNotIn("private-", str(discovered))
        self.assertFalse(
            search(
                reaction,
                cmd,
                out | {"toolUseResult": {"stdout": "failed"}},
                cmd,
                out,
                q="",
            )
        )
        self.assertFalse(search(reaction, msg | {"cwd": "/other"}, cmd, out, q=""))
        self.assertFalse(
            search(
                reaction,
                msg | {"message": {"content": "my password is hidden"}},
                cmd,
                out,
                q="",
            )
        )
        search(msg, cmd, out, msg)
        with patch.object(Path, "home", return_value=self.home):
            card = approved.review(
                self.home, "game", "bridge crossing", hit["review_key"]
            )
            self.assertNotIn("abcdef12", str(card))
        self.assertEqual(
            len(search(*([msg] * 8), cmd, out, q="abcdef12" + "a" * 32)), 5
        )
        self.assertFalse(search(msg, out))
        self.assertFalse(search(msg, cmd, out, q="a123456"))
        self.assertFalse(search(msg, cmd, out | {"timestamp": "2026-10-01T00:05:01Z"}))
        self.assertFalse(search(msg, cmd, out | {"timestamp": "2026-09-30T23:59:59Z"}))
        self.assertFalse(
            search(
                msg,
                cmd,
                out
                | {"toolUseResult": {"stdout": "[main 1234567] x\n[main abcdef12] y"}},
            )
        )
        self.assertFalse(
            search(msg, cmd, out | {"toolUseResult": {"stdout": "failed"}}, cmd, out)
        )
        self.assertFalse(search(msg, msg | {"cwd": "/music"}, cmd, out))
        self.assertFalse(
            search(msg, msg | {"message": {"content": "my password is gray"}}, cmd, out)
        )
        with self.assertRaises(ValueError):
            search(msg, cmd, out, q="abcdef12 abcdef13")
        with self.assertRaises(ValueError):
            search(msg, cmd, out, q="abcdef")

    def test_after_experiment_folder(self):
        from tape import approved, review_links

        msg = json.loads(self.log.read_text().splitlines()[0])
        (self.home / "bench-media.json").write_text(json.dumps({"root": "/archive"}))
        call = msg | {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "id",
                        "name": "Bash",
                        "input": {"command": "list ../archive/run/secret-folder"},
                    }
                ],
            },
        }
        out = msg | {
            "message": {"content": [{"type": "tool_result", "tool_use_id": "id"}]},
            "toolUseResult": {"stdout": "terminal-only"},
        }
        data = {
            "aliases": {},
            "sources": {
                "file": {"file": "run/secret-folder/a.jpg"},
                "other": {"file": "run/other/b.jpg"},
            },
            "findings": [
                {
                    "id": k,
                    "device": "Reader",
                    "topic": "clock",
                    "controller": "Panel",
                    "sdk_link": "unknown",
                    "sdk_commit": None,
                    "sources": [k],
                }
                for k in ("file", "other")
            ],
        }
        links = review_links.ReviewLinks(data)
        late = msg | {"timestamp": "2026-10-01T08:00:00Z"}

        def search(*rows, q="file"):
            self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
            self.scan()
            with patch.object(review_links, "for_project", return_value=links):
                return browse(
                    self.home,
                    "game",
                    q,
                    dialogue=True,
                    user=self.home,
                    ranking="after_folder",
                )["rows"]

        hits = search(call, out, late, late, late, late)
        self.assertEqual(len(hits), 3)
        hit = hits[-1]
        self.assertEqual(
            hit["after_folder"],
            {"id": "file", "line": 2, "seconds": 28800, "position": 1},
        )
        self.assertNotIn("terminal-only", str(hits))
        self.assertNotIn("secret-folder", str(hits))
        self.assertNotIn("cited_by", hit)
        with patch.object(Path, "home", return_value=self.home):
            card = approved.review(
                self.home, "game", "bridge crossing", hit["review_key"]
            )
            self.assertNotIn("after_folder", str(card))
        self.assertFalse(search(call, out, late, q="other"))
        self.assertFalse(
            search(
                call, out, msg | {"message": {"content": "my password is gray"}}, late
            )
        )
        self.assertFalse(search(call, out, msg | {"cwd": "/music"}, late))
        self.assertFalse(
            search(call, out, late | {"timestamp": "2026-10-02T00:00:01Z"})
        )
        self.assertFalse(
            search(call, out, late | {"timestamp": "2026-09-30T23:59:59Z"})
        )
        self.assertFalse(
            search(
                call, out | {"toolUseResult": {"stdout": "/archive/run/other"}}, late
            )
        )
        self.assertFalse(search(out, late))
        self.assertFalse(
            search(
                call
                | {
                    "message": json.loads(
                        json.dumps(call["message"]).replace(
                            "secret-folder", "secret-folder-copy"
                        )
                    )
                },
                out,
                late,
            )
        )
        data["sources"]["other"]["file"] = "run/secret-folder/also.jpg"
        links = review_links.ReviewLinks(data)
        self.assertFalse(search(call, out, late))

    def test_dated_private_search(self):
        def find(text, **options):
            return browse(
                self.home, "game", text, user=self.home, dialogue=True, **options
            )

        for mode in ("turn", "linked", "pair", "adjacent", "cues", "cue_reply"):
            self.assertEqual(
                find("Which bridge as of 2026-09-30?", ranking=mode)["total"], 0
            )
        self.assertEqual(find("bridge", as_of="2026-09-30")["total"], 0)
        self.assertEqual(find("bridge", as_of="2026-10-01")["total"], 2)
        with patch(
            "tape.local_history.review_links.for_project", side_effect=AssertionError
        ):
            data = find(
                "As of 2026-09-30T20:00:00-04:00, Which bridge?", ranking="linked"
            )
            self.assertEqual(data["total"], 2)
            self.assertEqual(data["query"], "Which bridge?")
            self.assertFalse(data["has_archive"])
        for options in (
            {"as_of": "invalid"},
            {"as_of": None},
            {"as_of": "2026-10-01T00:00"},
            {"as_of": "2026-10-01", "cited": True},
            {"as_of": "2026-10-01", "recordings": True},
            {"as_of": "2026-10-01", "ranking": "before_commit"},
            {"as_of": "2026-10-01", "ranking": "after_folder"},
        ):
            with self.assertRaises(ValueError):
                find("bridge", **options)
        with self.assertRaises(ValueError):
            find("bridge as of 2026-09-30", ranking="pair", as_of="2026-10-01")

    def test_cutoff_excludes_later_replies_and_corrections(self):
        def message(text, second, role="user"):
            msg = {"role": role, "content": text}
            if role == "assistant":
                msg.update(
                    content=[{"type": "text", "text": text}], stop_reason="end_turn"
                )
            return {
                "type": role,
                "cwd": "/game",
                "timestamp": f"2026-10-02T00:00:0{second}Z",
                "message": msg,
            }

        rows = [
            message("The gate is still broken", 0),
            message("Inspect the hinges", 1, "assistant"),
            message("The gate is not still broken", 2),
        ]
        self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.scan()

        def find(q, **kw):
            return browse(
                self.home,
                "game",
                q,
                user=self.home,
                dialogue=True,
                ranking="adjacent",
                **kw,
            )

        cutoff = "2026-10-02T00:00:00Z"
        self.assertTrue(find("hinges")["total"])
        self.assertFalse(find("hinges", as_of=cutoff)["total"])
        self.assertIn("opposite_statements", find("gate")["rows"][0])
        result = find("gate", as_of=cutoff)
        self.assertEqual(result["total"], 1)
        self.assertNotIn("opposite_statements", result["rows"][0])
        self.assertNotIn("not still broken", json.dumps(result))
        self.assertEqual(result["rows"][0]["neighbors"], [])

    def test_through_message_holds_exact_line_and_scope(self):
        from tape.local_history import through_message

        def user(text, second=1):
            return {
                "type": "user",
                "cwd": "/game",
                "timestamp": f"2026-10-02T00:00:0{second}Z",
                "message": {"content": text},
            }

        rows = [
            user("Earlier"),
            user("my password is blue"),
            user("Try the hinges"),
            user("That is worse"),
            user("Later correction"),
        ]
        self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.scan()
        (hit,) = browse(self.home, "game", "That is worse", user=self.home)["rows"]
        session, key = hit["source"]["session"], hit["review_key"]

        def window(scope="game", ident=session, token=key):
            return through_message(self.home, scope, ident, token, user=self.home)[
                "rows"
            ]

        self.assertEqual(
            [r["quote"] for r in window()], ["Try the hinges", "That is worse"]
        )
        for opts in (
            {"scope": "music"},
            {"ident": "f" * 64},
            {"token": "a" * 64},
            {"token": "../"},
        ):
            with self.assertRaises(ValueError):
                window(**opts)
        self.log.write_text(
            self.log.read_text().replace("That is worse", "That is better")
        )
        with self.assertRaises(ValueError):
            window()
        rows = [user(str(i)) for i in range(24)] + [user("After", 0)]
        self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.scan()
        for term, n in (("23", 20), ("After", 1)):
            (row,) = browse(self.home, "game", term, user=self.home)["rows"]
            self.assertEqual(len(window(token=row["review_key"])), n)

    def test_paired_label_leads_stay_private(self):
        from tape import approved
        from tape.label_context import LabelIndex

        labels = ["Harbor", "Harbor Gate", "night", "fog", "weather"]
        (self.home / "history-labels.json").write_text(json.dumps({"game": labels}))
        msg = json.loads(self.log.read_text().splitlines()[0])
        cmd = msg | {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "one",
                        "name": "Bash",
                        "input": {"command": "inspect harbor-gate private-command"},
                    }
                ],
            },
        }
        out = msg | {
            "message": {"content": [{"type": "tool_result", "tool_use_id": "one"}]},
            "toolUseResult": {"stdout": "night weather hidden-output"},
        }
        reply = msg | {
            "timestamp": "2026-10-01T00:05:00Z",
            "message": {"content": "That looks worse."},
        }

        def search(*rows, **kw):
            self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
            self.scan()
            return browse(
                self.home,
                "game",
                "Harbor Gate night fog",
                ranking="after_labels",
                dialogue=True,
                user=self.home,
                **kw,
            )["rows"]

        (hit,) = search(msg, cmd, out, reply, as_of=reply["timestamp"])
        self.assertEqual(
            hit["after_labels"],
            {
                "line": 3,
                "seconds": 300,
                "matched": ("Harbor Gate", "night"),
                "other_labels": 1,
                "requested": 3,
            },
        )
        for term in ("private-command", "hidden-output", "weather"):
            self.assertNotIn(term, str(hit))
        self.assertFalse(search(cmd, out, reply, as_of=msg["timestamp"]))
        self.assertFalse(
            search(cmd, out, reply | {"timestamp": "2026-10-01T00:05:01Z"})
        )
        self.assertFalse(
            search(cmd, out, reply | {"timestamp": "2026-09-30T23:59:59Z"})
        )
        self.assertFalse(
            search(
                cmd, out, msg | {"message": {"content": "my password is red"}}, reply
            )
        )
        self.assertFalse(search(cmd, out, msg | {"cwd": "/music"}, reply))
        self.assertFalse(search(out, reply))
        self.assertFalse(
            search(cmd, out | {"toolUseResult": {"stdout": "nightfall"}}, reply)
        )
        with self.assertRaises(ValueError):
            search(cmd, out, reply, recordings=True)
        with self.assertRaises(ValueError):
            LabelIndex(labels, "harbor gate private-command")
        (hit,) = search(cmd, out, reply)
        with patch.object(Path, "home", return_value=self.home):
            card = approved.review(self.home, "game", "gate test", hit["review_key"])
        self.assertNotIn("after_labels", str(card))
        self.assertNotIn("Harbor", str(packet(self.home, "Laptop")))
