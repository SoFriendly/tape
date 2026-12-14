import json
import secrets
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tape import LiveTape
from tape.fact_client import bind_fact
from tape.play import START, play
from tape.shared import SharedServer
from tape.visual_game import visual_game


@contextmanager
def service(tape, follow=False):
    token = secrets.token_hex(32)
    agents = {"agent": {"token": token, "mode": "write"}}
    with SharedServer(tape, agents, follow=follow) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()

        def call(op="catch_up", **body):
            req = Request(
                f"http://127.0.0.1:{server.server_port}/v1/{op}",
                json.dumps(body).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + token,
                },
            )
            with urlopen(req, timeout=6) as response:
                return json.load(response)

        try:
            yield call
        finally:
            server.shutdown()
            thread.join()


class FollowTests(TestCase):
    def test_bind_explicit_conditions(self):
        args = {"action": "take key", "field": "event.count"}
        hit = bind_fact(
            "What did I type on my 101st failed attempt to take the key?", args
        )
        self.assertEqual(
            hit,
            {
                "field": "event.player",
                "action": "take key",
                "succeeded": False,
                "occurrence": 101,
            },
        )
        self.assertNotIn("occurrence", args)
        self.assertIsNone(bind_fact("My first and second attempts", {}))
        self.assertIsNone(bind_fact("My first attempt and last attempt", args))
        self.assertIsNone(
            bind_fact("What did I type the 3th time I took the key?", args)
        )
        result = bind_fact(
            "Was my first attempt to take the key successful?",
            args | {"succeeded": True},
        )
        self.assertEqual(
            result, {"action": "take key", "field": "event.succeeded", "occurrence": 1}
        )
        self.assertEqual(
            bind_fact(
                "Where was I three turns before my most recent successful attempt to take the key?",
                args,
            ),
            {
                "action": "take key",
                "field": "state.player.location",
                "offset": -3,
                "occurrence": "last",
                "succeeded": True,
            },
        )
        self.assertEqual(
            bind_fact(
                "How many failed attempts to take the key?",
                args | {"field": "event.succeeded"},
            ),
            args | {"succeeded": False},
        )

    def test_wait(self):
        with (
            LiveTape(codec="zstd") as tape,
            service(tape) as call,
            ThreadPoolExecutor(2) as pool,
        ):
            for invalid in (-1, 5001, True, 1.2, "100"):
                with self.assertRaises(HTTPError) as cm:
                    call(wait_ms=invalid)
                self.assertEqual(cm.exception.code, 400)
            page = call(concept="target", fields=["number"], wait_ms=10)
            self.assertEqual(page["records"], [])
            started = Event()
            read = tape.catch_up

            def check(**args):
                response = read(**args)
                started.set()
                return response

            with patch.object(tape, "catch_up", side_effect=check):
                future = pool.submit(call, cursor=page["cursor"], wait_ms=3000, limit=1)
                self.assertTrue(started.wait(1))
                started.clear()
                call("remember", value={}, concepts=["other"])
                self.assertTrue(started.wait(1))
                self.assertFalse(future.done())
                tape.put_many(
                    [(0, {"number": 1, "more": 4}), (1, {"number": 2})],
                    agent="test",
                    concepts=["target"],
                )
                hit = future.result()
            self.assertTrue(hit["more"])
            self.assertEqual(hit["records"][0]["value"], {"number": 1})
            call("remember", value={"number": 3}, concepts=["target"])
            tail = call(cursor=hit["cursor"], wait_ms=3000)
            self.assertEqual([r["value"] for r in tail["records"]], [{"number": 2}])
            self.assertEqual(
                call(cursor=tail["cursor"])["records"][0]["value"], {"number": 3}
            )
            reset = call(cursor=tail["cursor"] | {"stream": "wrong"}, wait_ms=3000)
            self.assertEqual(reset["status"], "reset")

    def test_visual(self):
        with TemporaryDirectory() as tmp, visual_game(Path(tmp) / "game") as game:
            game.record(START, [])
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tape.shared",
                    "--database",
                    str(Path(tmp) / "game"),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("--follow-visual", result.stderr)
            with (
                visual_game(Path(tmp) / "game", read_only=True) as reader,
                service(reader.tape, True) as call,
                ThreadPoolExecutor(1) as pool,
            ):
                for op in ("remember", "remember_many"):
                    with self.assertRaises(HTTPError) as cm:
                        call(op, value="bad")
                    self.assertEqual(cm.exception.code, 403)
                self.assertEqual(len(game), 1)
                page = call(concept="take key", fields=["events"])
                f = pool.submit(call, cursor=page["cursor"], wait_ms=3000)
                play(game, "saw", "look")
                play(game, "pickup", "take key")
                hit = f.result()
                self.assertEqual(
                    hit["records"][0]["value"]["events"][0]["player"], "pickup"
                )
                play(game, "again", "take key")
                self.assertEqual(call("recall", concept="take key")["time_ms"], 3)
                game.tape.flush()
                self.assertIn(
                    "png_base64",
                    call(
                        "picture", id=4, require_lossless=True, box=[544, 144, 896, 352]
                    ),
                )
                self.assertEqual(reader.tape.pending, 0)
                self.assertEqual(call("find", concept="look")["matches"][0]["id"], 2)
                self.assertEqual(call(cursor=hit["cursor"])["records"][0]["id"], 4)

    def test_facts(self):
        with TemporaryDirectory() as tmp, visual_game(Path(tmp) / "game") as game:
            game.record(START, [])
            for i, action in enumerate(
                ("take key", "take key", "drop key", "take key", "take key"), 1
            ):
                play(game, "secret-" + str(i), action)
            game.tape.flush()
            with (
                visual_game(Path(tmp) / "game", read_only=True) as reader,
                service(reader.tape, True) as call,
            ):
                select = {"field": "event.player", "action": "take key"}
                self.assertEqual(call("fact", **select), {"status": "ambiguous"})
                result = call("fact", **select, since=2, through=4, occurrence=2)
                self.assertEqual(
                    result,
                    {
                        "status": "ok",
                        "value": "secret-4",
                        "turn": 4,
                        "id": 5,
                        "anchor": 4,
                        "field": "event.player",
                    },
                )
                self.assertEqual(
                    call("fact", **select, since=2, through=4, succeeded=False)[
                        "value"
                    ],
                    "secret-2",
                )
                self.assertEqual(
                    call("fact", **select, succeeded=False, occurrence="last")["value"],
                    "secret-5",
                )
                self.assertEqual(
                    call("fact", **select, since=2, through=4, occurrence=3),
                    {"status": "unknown"},
                )
                hit = call(
                    "fact",
                    field="state.inventory.key",
                    action="take key",
                    succeeded=True,
                    occurrence=2,
                    offset=-1,
                )
                self.assertEqual((hit["turn"], hit["anchor"], hit["value"]), (3, 4, 0))
                self.assertEqual(
                    call("fact", field="event.player", turn=0), {"status": "unknown"}
                )
                with patch.object(reader.tape, "recall", side_effect=AssertionError):
                    result = call(
                        "fact",
                        field="event.count",
                        action="take key",
                        succeeded=False,
                        since=1,
                        through=4,
                    )
                    self.assertEqual(result["value"], 1)
                play(game, "secret-6", "drop key")
                self.assertEqual(call("fact", field="state.inventory.key")["value"], 0)
                for extra in (
                    {"turn": 0},
                    {"occurrence": False},
                    {"occurrence": 0},
                    {"occurrence": "2"},
                    {"succeeded": 1},
                    {"offset": 1.0},
                    {"field": "reference_checksum"},
                    {"field": "event.count", "offset": 1},
                ):
                    with self.assertRaises(HTTPError) as e:
                        call("fact", **(select | extra))
                    self.assertEqual(e.exception.code, 400)
