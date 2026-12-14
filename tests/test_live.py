import base64
import json
import secrets
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
from PIL import Image

from tape import LiveTape
from tape.dm import read_tick
from tape.live import LossyPictureError, _decode_rgb, _repair, _restore
from tape.shared import SharedServer
from tape.stream import ask_observation, inspect_observation


class LiveTests(unittest.TestCase):
    def test_timeline(self):
        with LiveTape(max_delay=60, batch_size=4, max_segments=2) as t:
            data = {"where": "Zürich"}
            a = t.put(data, agent="a", time_ms=55, concepts=["Office", "team"])
            data.clear()
            self.assertEqual(t.recall(a)["value"]["where"], "Zürich")
            self.assertEqual(t.batches, 0)
            t.flush()
            b = t.put("second", agent="b", time_ms=55, concepts=["office"])
            c = t.put("late", agent="c", time_ms=4)
            t.flush()
            self.assertEqual(
                [r["id"] for r in t.find("OFFICE", since_ms=55, until_ms=55)], [b, a]
            )
            self.assertEqual([r["id"] for r in t.find(after_id=a)], [b, c])
            self.assertEqual(t.recall(c)["value"], "late")
            self.assertEqual(t.recall(a)["value"]["where"], "Zürich")
            t.put(None, agent="d")
            t.flush()
            self.assertEqual(t.batches, 3)
            with self.assertRaises(KeyError):
                t.recall(a)
            self.assertFalse(t.find("team"))
            with self.assertRaises(ValueError):
                t.put("a" * 4095, agent="d")

    def test_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "t.db"
            with LiveTape(path, max_delay=0.01) as t:
                key = t.put(False, agent="bot")
                with t.cv:
                    self.assertTrue(t.cv.wait_for(lambda: t.batches == 1, timeout=5))
                self.assertIsNone(
                    t.db.execute("SELECT raw FROM memories").fetchone()[0]
                )
                t.put(23, agent="bot")
            with LiveTape(path) as t:
                self.assertIs(t.recall(key)["value"], False)
                self.assertEqual(t.recall(key + 1)["value"], 23)

    def test_recover_pending_after_encoder_failure(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "recovery.db"
            with patch(
                "tape.live.LiveEncoder.encode", side_effect=RuntimeError("failed")
            ):
                t = LiveTape(path, max_delay=60)
                key = t.put("pending", agent="writer")
                with self.assertRaises(RuntimeError):
                    t.flush()
                with self.assertRaises(RuntimeError):
                    t.close()
            with LiveTape(path) as t:
                t.flush()
                self.assertEqual(t.batches, 1)
                self.assertEqual(t.recall(key)["value"], "pending")

    def test_exact_tick(self):
        with LiveTape(codec="zstd") as t:
            t.put(
                {"gold": 7, "other": "hidden"},
                time_ms=1,
                agent="game",
                concepts=["campaign"],
            )

            def lookup(q):
                return read_tick(
                    t,
                    q,
                    concept="campaign",
                    fields=["gold"],
                    model=lambda _: ("gold", 5),
                )[0]

            self.assertEqual(lookup("Gold at tick 1?")["value"], {"gold": 7})
            self.assertIsNone(lookup("Gold at tick 2?"))
            with self.assertRaises(ValueError):
                lookup("Compare tick 1 and tick 2")

    def test_projected_history(self):
        with LiveTape(codec="zstd", max_delay=60) as t:
            t.put(
                {"hp": 42, "note": "later"},
                time_ms=50,
                agent="a",
                concepts=["Campaign"],
            )
            t.put({"hp": 4, "note": "old"}, time_ms=1, agent="b", concepts=["campaign"])
            t.put(
                {"hp": 6, "note": "corrected"},
                time_ms=1,
                agent="b",
                concepts=["campaign"],
            )
            for _ in range(2):
                for n, expected in enumerate([2, 3, 1], 1):
                    self.assertEqual(
                        t.recall(concept="Campaign", occurrence=n)["id"], expected
                    )
                with self.assertRaises(KeyError):
                    t.recall(concept="campaign", occurrence=3, until_ms=10)
                with self.assertRaises(ValueError):
                    t.recall(1, occurrence=1)
                for number in (True, 1.0, -1, 0, "1"):
                    with self.assertRaises(ValueError):
                        t.recall(concept="campaign", occurrence=number)
                hit = t.recall(concept="campaign", until_ms=10, fields=["hp"])
                self.assertEqual(hit["value"], {"hp": 6})
                self.assertEqual(hit["id"], 3)
                self.assertEqual(t.recall(concept="campaign")["id"], 1)
                with self.assertRaises(KeyError):
                    t.recall(concept="campaign", until_ms=0)
                with self.assertRaises(ValueError):
                    t.recall(1, fields=["missing"])
                with self.assertRaises(ValueError):
                    t.recall(1, concept="campaign")
                t.flush()

    def test_observation_uses_one_memory(self):
        with (
            LiveTape(codec="hybrid", max_delay=60) as tape,
            patch("tape.stream.inspect_frame") as vision,
        ):
            for i, color in enumerate(("red", None, "blue")):
                image = Image.new("RGB", (960, 576), color) if color else None
                tape.put(
                    {"hp": i, "secret": "other"},
                    agent="dm",
                    concepts=["unlock"],
                    image=image,
                    time_ms=i,
                )
            tape.flush()

            def ask(n):
                return inspect_observation(
                    tape, "What color?", concept="unlock", occurrence=n, fields=["hp"]
                )

            self.assertEqual(ask(2)["status"], "no_picture")
            with self.assertRaises(KeyError):
                ask(4)
            with patch.object(tape, "picture", side_effect=KeyError):
                self.assertEqual(ask(1)["status"], "unavailable")
            vision.assert_not_called()
            vision.return_value = ("red", 42)
            answer = ask(1)
            self.assertEqual(answer["record"]["value"], {"hp": 0})
            self.assertEqual(answer["reply"], "red")
            self.assertGreater(vision.call_args.args[0].getpixel((100, 100))[0], 240)
            vision.return_value = ("UNKNOWN", 40)
            answer = ask(3)
            self.assertEqual(answer["status"], "unknown")
            self.assertIsNone(answer["reply"])
            self.assertGreater(vision.call_args.args[0].getpixel((100, 100))[2], 240)

    def test_visual_event_routing(self):
        with LiveTape(codec="zstd") as tape, patch("tape.stream.qwen") as model:
            for i in range(2):
                tape.put({"receipt": i}, agent="game", concepts=["unlock"])

            def ask(phrase):
                return ask_observation(
                    tape, "What code appeared " + phrase + "?", ["unlock"]
                )

            for phrase in [
                "when I unlocked",
                "the 2th time I unlocked",
                "the first time I failed to unlock",
                "the first time I successfully unlocked",
                "before the first time I unlocked",
                "the second time I unlocked and the third time I looked",
            ]:
                self.assertEqual(ask(phrase)["status"], "invalid")
            model.assert_not_called()
            model.return_value = ("unlock", 30)
            self.assertEqual(
                ask("the second time I unlocked")["record"]["value"], {"receipt": 1}
            )
            self.assertEqual(
                ask("the last time I unlocked")["record"]["value"], {"receipt": 1}
            )
            self.assertEqual(ask("the third time I unlocked")["status"], "missing")
            model.return_value = ("wrong", 30)
            self.assertEqual(ask("the first time I unlocked")["status"], "invalid")

    def test_custom_extractor_and_constrained_event(self):
        with (
            LiveTape(codec="zstd", max_segments=None) as tape,
            patch("tape.stream.qwen") as text,
            patch("tape.stream.inspect_frame") as vision,
            patch("tape.fact_client.qwen_call") as choose,
        ):
            tape.put_clip(
                [
                    (i, {"turn": i}, ["look"], Image.new("RGB", (960, 576), color))
                    for i, color in enumerate(("red", "blue"))
                ],
                agent="game",
                picture_codec="rgb",
            )

            def select(extract):
                return ask_observation(
                    tape,
                    "Which color appeared the second time I looked?",
                    ["look"],
                    choose=choose,
                    extract=extract,
                    box=(0, 0, 16, 16),
                    require_lossless=True,
                )

            def color(image, question):
                self.assertEqual(question, "Which color appeared?")
                self.assertEqual(image.size, (16, 16))
                return "blue" if image.getpixel((0, 0)) == (0, 0, 255) else "red"

            choose.return_value = ("event_context", {"action": "look"}, 24)
            result = select(color)
            self.assertEqual(result["record"]["value"], {"turn": 1})
            self.assertEqual(result["reply"], "blue")
            self.assertEqual((result["tokens"], result["plan_tokens"]), (0, 24))
            self.assertEqual(select(lambda *_: None)["status"], "unknown")
            with self.assertRaises(ValueError):
                select(lambda *_: 12)
            for name, args in [
                ("other", {"action": "look"}),
                ("event_context", {"action": "look", "turn": 1}),
                ("event_context", {"action": "unknown"}),
                ("event_context", {"action": "unlock"}),
            ]:
                choose.return_value = (name, args, 10)
                self.assertEqual(
                    select(lambda *_: self.fail("invalid route"))["status"], "invalid"
                )
            text.assert_not_called()
            vision.assert_not_called()

    def test_malformed_selection_retry_respects_unknown(self):
        with (
            LiveTape(codec="zstd") as tape,
            patch("tape.fact_client.qwen_call") as choose,
        ):
            tape.put({"gold": 7}, agent="game", concepts=["go inn"])

            def query():
                return ask_observation(
                    tape,
                    "What was visible the first time I went to the inn?",
                    ["go inn"],
                    choose=choose,
                    retry=True,
                )

            choose.side_effect = [
                ("event_context", {"action": "go"}, 12),
                ("event_context", {"action": "go inn"}, 14),
            ]
            answer = query()
            self.assertEqual(answer["plan_tokens"], 26)
            self.assertEqual(answer["status"], "no_picture")
            choose.side_effect = [("event_context", {"action": "unknown"}, 13)]
            self.assertEqual(query(), {"status": "invalid", "plan_tokens": 13})
            choose.side_effect = [(None, None, 8)] * 2
            self.assertEqual(query(), {"status": "invalid", "plan_tokens": 16})

    def test_lossless_rgb(self):
        rng = np.random.default_rng(345)
        image = Image.fromarray(rng.integers(0, 256, (576, 960, 3), dtype=np.uint8))
        expected = []

        def entries():
            for i in range(5):
                image.putpixel((i, i), (i, 255 - i, 0))
                expected.append(image.tobytes())
                yield i, {"turn": i}, ["view"], image

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rgb.db"
            with (
                patch("tape.live.LiveEncoder", side_effect=AssertionError),
                LiveTape(path, codec="zstd", max_delay=60) as tape,
            ):
                tape.put("pending", agent="other")
                keys = tape.put_clip(entries(), agent="camera", picture_codec="xor")
                self.assertEqual(tape.video_batches, 0)
                self.assertEqual(tape.batches, 2)
                blob = tape.db.execute("select data from clips").fetchone()[0]
                with self.assertRaises(ValueError):
                    _decode_rgb(blob, 4)
                with self.assertRaises(ValueError):
                    tape.put_clip(
                        [(0, {}, [], image.convert("RGBA"))],
                        agent="camera",
                        picture_codec="rgb",
                    )
                self.assertEqual(tape.last, keys[-1])
            with LiveTape(path, codec="hybrid") as tape:
                tape.put_clip(
                    [(8, {}, [], Image.new("RGB", (960, 576), "green"))], agent="camera"
                )
                self.assertGreater(tape.picture(tape.last).getpixel((1, 1))[1], 100)
                with patch("tape.live.vt_decode_color", side_effect=AssertionError):
                    with self.assertRaises(LossyPictureError):
                        tape.picture(tape.last, require_lossless=True)
                    with self.assertRaises(ValueError):
                        tape.picture(keys[0], require_lossless="false")
                    for i in [4, 1, 3, 0, 2]:
                        self.assertEqual(
                            tape.picture(keys[i], require_lossless=True).tobytes(),
                            expected[i],
                        )
                        self.assertEqual(tape.recall(keys[i])["value"], {"turn": i})
                with tape.db:
                    tape.db.execute(
                        "UPDATE clips SET data=? WHERE id=?", (blob[:-1], keys[-1])
                    )
                with self.assertRaisesRegex(RuntimeError, "checksum"):
                    tape.picture(keys[0])

    def test_lossless_region_with_cpu_background(self):
        box = (2, 5, 913, 165)
        sub = (10, 6, 24, 8)
        overlap = (0, 3, 100, 180)
        rng = np.random.default_rng(72)
        images = [
            Image.fromarray(rng.integers(256, size=(576, 960, 3), dtype=np.uint8))
            for _ in range(3)
        ]
        raw = [im.tobytes() for im in images]
        rows = [(i, {"index": i}, [], im) for i, im in enumerate(images)]
        with (
            tempfile.TemporaryDirectory() as d,
            patch("tape.live.LiveEncoder", side_effect=AssertionError),
            patch("tape.live.vt_decode_color", side_effect=AssertionError),
        ):
            path = Path(d) / "cpu.db"
            with LiveTape(path, codec="zstd", exact_box=box) as t:
                direct = t.put_clip(rows, agent="a", picture_codec="rgb")
            with LiveTape(path, codec="zstd") as t:
                self.assertEqual(t.exact_box, box)
                xor = t.put_clip(rows, agent="a", picture_codec="xor")
                self.assertEqual(t.video_batches, 0)
                self.assertEqual(raw, [im.tobytes() for im in images])
                for keys in (xor, direct):
                    for j in (2, 0, 1):
                        key = keys[j]
                        with patch("tape.live._decode_rgb", side_effect=AssertionError):
                            for crop in (box, sub):
                                self.assertEqual(
                                    t.picture(
                                        key, box=crop, require_lossless=True
                                    ).tobytes(),
                                    images[j].crop(crop).tobytes(),
                                )
                        self.assertEqual(
                            t.picture(key, require_lossless=True).tobytes(), raw[j]
                        )
                        self.assertEqual(
                            t.picture(
                                key, box=overlap, require_lossless=True
                            ).tobytes(),
                            images[j].crop(overlap).tobytes(),
                        )

    def test_exact_region(self):
        box = (3, 7, 158, 120)
        sub = (10, 20, 90, 100)
        im = Image.fromarray(
            np.random.default_rng(17).integers(256, size=(576, 960, 3), dtype=np.uint8)
        )
        original = im.tobytes()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "region.db"
            with LiveTape(path, codec="hybrid", exact_box=box, max_delay=60) as t:
                first = t.put({}, agent="dm", image=im)
                self.assertEqual(
                    t.picture(first, box=sub, require_lossless=True).tobytes(),
                    im.crop(sub).tobytes(),
                )
                t.put("text", agent="dm")
                last = t.put({}, agent="dm", image=Image.new("RGB", im.size, "blue"))
                t.flush()
                with self.assertRaises(ValueError):
                    t.put({}, agent="dm", image=im.convert("RGBA"))
            with self.assertRaises(ValueError):
                LiveTape(path, codec="hybrid", exact_box=sub)
            with LiveTape(path, codec="hybrid") as t:
                self.assertEqual(t.exact_box, box)
                direct = t.put_clip([(3, {}, [], im)], agent="dm")[0]
                self.assertEqual(im.tobytes(), original)
                with patch("tape.live.vt_decode_color", side_effect=AssertionError):
                    self.assertEqual(
                        t.picture(last, box=box, require_lossless=True).getpixel(
                            (0, 0)
                        ),
                        (0, 0, 255),
                    )
                    for key in [direct, first]:
                        self.assertEqual(
                            t.picture(
                                key, box=list(sub), require_lossless=True
                            ).tobytes(),
                            im.crop(sub).tobytes(),
                        )
                        for outside in (None, (2, 7, 158, 120)):
                            with self.assertRaises(LossyPictureError):
                                t.picture(key, box=outside, require_lossless=True)
                for crop in [None, (0, 0, 160, 124)]:
                    self.assertEqual(
                        t.picture(first, box=crop).crop(box).tobytes(),
                        im.crop(box).tobytes(),
                    )
                for invalid in [
                    (True, 1, 2, 3),
                    (-1, 1, 2, 3),
                    (5, 1, 5, 2),
                    (0, 0, 961, 576),
                    [1],
                ]:
                    with self.assertRaises(ValueError):
                        t.picture(first, box=invalid)
                with t.db:
                    t.db.execute("UPDATE clips SET data=zeroblob(20)")
                with self.assertRaisesRegex(RuntimeError, "checksum"):
                    t.picture(first, box=box)

    def test_lossless_requirement(self):
        token = secrets.token_hex(32)
        agents = {"reader": {"token": token, "mode": "read"}}
        with (
            LiveTape(codec="hybrid", exact_box=(5, 5, 50, 50)) as tape,
            SharedServer(tape, agents) as server,
        ):
            row = (9, {"hp": 6}, ["look"], Image.new("RGB", (960, 576), (1, 8, 47)))
            lossy = tape.put_clip([row], agent="dm")[0]
            exact = tape.put_clip([row], agent="dm", picture_codec="rgb")[0]
            with patch("tape.stream.inspect_frame") as model:
                result = inspect_observation(
                    tape, "Color?", concept="look", occurrence=1, require_lossless=True
                )
                self.assertEqual(result["status"], "lossy")
                self.assertEqual(result["record"]["value"], {"hp": 6})
                model.assert_not_called()
            thread = Thread(target=server.serve_forever)
            thread.start()

            def get(key, box=None):
                req = Request(
                    f"http://127.0.0.1:{server.server_port}/v1/picture",
                    json.dumps(
                        {"id": key, "require_lossless": True, "box": box}
                    ).encode(),
                    headers={
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    },
                )
                with urlopen(req, timeout=5) as response:
                    return json.load(response)["png_base64"]

            try:
                with self.assertRaises(HTTPError) as error:
                    get(lossy)
                self.assertEqual(error.exception.code, 409)
                with Image.open(
                    BytesIO(base64.b64decode(get(lossy, [6, 6, 30, 30])))
                ) as crop:
                    self.assertEqual(
                        crop.tobytes(), row[-1].crop((6, 6, 30, 30)).tobytes()
                    )
                with Image.open(BytesIO(base64.b64decode(get(exact)))) as restored:
                    self.assertEqual(restored.tobytes(), row[-1].tobytes())
            finally:
                server.shutdown()
                thread.join()

    def test_mixed_clip_retention(self):
        with LiveTape(codec="hybrid", max_segments=1) as tape:
            entries = [
                (0, {}, ["observation"], Image.new("RGB", (960, 576), (7, 4, 9)))
            ]
            first = tape.put_clip(entries, agent="dm")[0]
            last = tape.put_clip(entries, agent="dm", picture_codec="rgb")[0]
            with self.assertRaises(KeyError):
                tape.picture(first)
            self.assertEqual(tape.picture(last).getpixel((0, 0)), (7, 4, 9))
            self.assertEqual(tape.video_batches, 1)
            self.assertEqual(tape.batches, 2)

    def test_atomic_visual_clip(self):
        image = Image.new("RGB", (960, 576), "red")

        def frames():
            yield 10, {"hp": 3}, ["move"], image
            image.paste("blue", (0, 0, 960, 576))
            yield 11, {"hp": 5}, ["move", "drink"], image

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "clip.db"
            with LiveTape(
                path, codec="hybrid", batch_size=2, max_segments=2, max_delay=60
            ) as tape:
                first = tape.put("earlier", agent="other")
                keys = tape.put_clip(frames(), agent="dm")
                self.assertEqual(keys, [first + 1, first + 2])
                self.assertEqual(
                    (tape.batches, tape.video_batches, tape.pending), (2, 1, 0)
                )
                self.assertEqual(
                    tape.db.execute("SELECT count(*) FROM staging").fetchone()[0], 0
                )
                self.assertEqual(tape.recall(first)["value"], "earlier")
                tape.put("later", agent="other")
                tape.flush()
                with self.assertRaises(KeyError):
                    tape.recall(first)
            with LiveTape(path, codec="zstd") as tape:
                self.assertEqual(tape.recall(concept="drink")["value"], {"hp": 5})
                self.assertEqual(
                    tape.recall(concept="move", occurrence=1)["value"], {"hp": 3}
                )
                self.assertGreater(tape.picture(keys[0]).getpixel((40, 40))[0], 240)
                self.assertGreater(tape.picture(keys[1]).getpixel((40, 40))[2], 240)
                with self.assertRaises(ValueError):
                    tape.put_clip(frames(), agent="dm")

    def test_clip_lookahead_is_bounded_and_snapshots_inputs(self):
        image = Image.new("RGB", (960, 576), "green")
        region = (0, 0, 32, 32)
        value = {"n": 1}
        tags = ["first"]
        entered, release, second, third = Event(), Event(), Event(), Event()
        with LiveTape(codec="hybrid", exact_box=region, max_segments=None) as tape:
            encode = tape._video.encode

            def delayed(frames):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("Commit was not released")
                return encode(frames)

            def source():
                yield [(1, value, tags, image)]
                value["n"] = 2
                tags[0] = "second"
                image.paste("red", region)
                second.set()
                yield [(2, value, tags, image)]
                third.set()
                yield [(3, "last", [], image)]

            with (
                patch.object(tape._video, "encode", delayed),
                ThreadPoolExecutor(1) as pool,
            ):
                job = pool.submit(tape.put_clips, source(), agent="camera")
                try:
                    self.assertTrue(entered.wait(2))
                    self.assertTrue(second.wait(2))
                    self.assertFalse(third.wait(0.1))
                    self.assertEqual(tape.last, 0)
                finally:
                    release.set()
                self.assertEqual(job.result(), 3)
            self.assertEqual(tape.recall(1)["value"], {"n": 1})
            self.assertEqual(tape.recall(1)["concepts"], ["first"])
            self.assertEqual(tape.recall(2)["value"], {"n": 2})
            self.assertEqual(tape.recall(3)["value"], "last")
            self.assertEqual(tape.picture(1, box=region).getpixel((1, 1)), (0, 128, 0))
            self.assertEqual(tape.picture(2, box=region).getpixel((1, 1)), (255, 0, 0))

    def test_clip_pipeline_preserves_successful_prefix(self):
        image = Image.new("RGB", (960, 576), "green")
        clip = [(0, "ok", [], image)]
        with LiveTape(codec="zstd") as tape:

            def write(source):
                return tape.put_clips(source, agent="dm", picture_codec="rgb")

            def broken_source():
                yield clip
                raise LookupError("producer failed")

            self.assertEqual(write([]), 0)
            with self.assertRaisesRegex(LookupError, "producer failed"):
                write(broken_source())
            self.assertEqual(tape.last, 1)
            with self.assertRaisesRegex(ValueError, "nonempty"):
                write([clip, [], clip])
            self.assertEqual(tape.last, 2)
            with (
                patch.object(tape, "_store", side_effect=RuntimeError("commit failed")),
                self.assertRaisesRegex(RuntimeError, "commit failed"),
            ):
                write([clip, clip])
            self.assertEqual(tape.last, 2)
            self.assertEqual(write([clip]), 1)
            self.assertEqual(tape.recall(3)["value"], "ok")

    def test_read_and_stage_during_hardware_encode(self):
        image = Image.new("RGB", (960, 576), "green")
        with LiveTape(codec="hybrid", batch_size=2, max_delay=60) as tape:
            first = tape.put("old", agent="player")
            tape.flush()
            entered, release = Event(), Event()
            encode = tape._video.encode

            def delayed(frames):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("Reader blocked during encode")
                return encode(frames)

            with (
                patch.object(tape._video, "encode", delayed),
                ThreadPoolExecutor(2) as pool,
            ):
                clip = pool.submit(tape.put_clip, [(1, "clip", [], image)], agent="dm")
                try:
                    self.assertTrue(entered.wait(2))
                    hit = pool.submit(tape.recall, first).result(timeout=2)
                    self.assertEqual(hit["value"], "old")
                    key = pool.submit(tape.put, "staged", agent="player").result(
                        timeout=2
                    )
                    self.assertEqual(tape.last, key)
                finally:
                    release.set()
                self.assertEqual(clip.result(), [key + 1])
                self.assertEqual(tape.recall(key)["value"], "staged")
                self.assertEqual(tape.recall(key + 1)["value"], "clip")

    def test_close_waits_for_encoder_before_releasing_session(self):
        tape = LiveTape(codec="hybrid")
        entered, release = Event(), Event()
        encode = tape._video.encode

        def delayed(frames):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("Close blocked with the database lock")
            return encode(frames)

        row = (1, "clip", [], Image.new("RGB", (960, 576), "blue"))
        with (
            patch.object(tape._video, "encode", delayed),
            ThreadPoolExecutor(2) as pool,
        ):
            clip = pool.submit(tape.put_clip, [row], agent="dm")
            try:
                self.assertTrue(entered.wait(2))
                closing = pool.submit(tape.close)
                with tape.cv:
                    self.assertTrue(tape.cv.wait_for(lambda: tape.closed, timeout=2))
                    self.assertFalse(closing.done())
            finally:
                release.set()
            with self.assertRaisesRegex(RuntimeError, "Stream closed"):
                clip.result()
            closing.result()
            self.assertIsNone(tape._video)
            self.assertEqual(tape.last, 0)

    def test_concurrent_clip_and_staged_writers(self):
        image = Image.new("RGB", (960, 576), "green")
        with LiveTape(
            codec="hybrid", batch_size=2, max_delay=60, max_segments=None
        ) as tape:

            def write(i):
                if i % 2:
                    return [tape.put([i, 0], agent="player", image=image)]
                return tape.put_clip(
                    [(i, [i, j], ["dm"], image) for j in range(2)], agent="dm"
                )

            with ThreadPoolExecutor(4) as pool:
                groups = list(pool.map(write, range(12)))
            tape.flush()
            self.assertEqual(
                sorted(k for group in groups for k in group), list(range(1, 19))
            )
            for i, keys in enumerate(groups):
                for j, key in enumerate(keys):
                    self.assertEqual(key, keys[0] + j)
                    record = tape.recall(key)
                    self.assertEqual(record["value"], [i, j])
                    self.assertTrue(record["has_picture"])
                    self.assertGreater(tape.picture(key).getpixel((40, 40))[1], 100)

    def test_clip_rollback(self):
        image = Image.new("RGB", (960, 576), "blue")
        row = (10, 1, ["action"], image)
        with LiveTape(codec="hybrid", batch_size=2) as tape:
            for batch in [
                [],
                [row] * 3,
                [row, (11, 2, [], None)],
                [row, (12, 3, [""], image)],
            ]:
                with self.assertRaises(ValueError):
                    tape.put_clip(batch, agent="dm")
            tape.db.executescript("""
                CREATE TEMP TRIGGER fail_clip BEFORE INSERT ON pictures
                WHEN NEW.position=1 BEGIN SELECT RAISE(ABORT,'test rollback'); END;
            """)
            with self.assertRaises(sqlite3.IntegrityError):
                tape.put_clip([row, row], agent="dm")
            for table in (
                "segments",
                "clips",
                "memories",
                "pictures",
                "tags",
                "tag_names",
                "staging",
            ):
                self.assertEqual(
                    tape.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0
                )
            self.assertEqual(
                (tape.last, tape.done, tape.batches, tape.video_batches), (0, 0, 0, 0)
            )
            tape.db.execute("DROP TRIGGER fail_clip")
            self.assertEqual(tape.put_clip([row], agent="dm"), [1])
            self.assertEqual(tape.recall(1)["value"], 1)

    def test_mixed_pictures(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "stream.db"
            with LiveTape(path, codec="hybrid", max_delay=60, max_segments=None) as t:
                im = Image.new("RGB", (960, 576), "red")
                first = t.put("a", agent="bot", image=im)
                text = t.put("b", agent="bot")
                im.paste("blue", (0, 0, 960, 576))
                last = t.put("c", agent="bot", image=im)
                self.assertEqual(
                    t.picture(first, require_lossless=True).getpixel((0, 0)),
                    (255, 0, 0),
                )
                self.assertTrue(t.recall(first)["has_picture"])
                self.assertFalse(t.recall(text)["has_picture"])
                with self.assertRaises(KeyError):
                    t.picture(text)
                t.flush()
                self.assertEqual(t.video_batches, 1)
                self.assertLess(len(t.db.serialize()), 500000)
                with patch("tape.live.vt_decode_color", side_effect=AssertionError):
                    self.assertEqual(t.recall(last)["value"], "c")
            with LiveTape(path, codec="hevc", max_segments=1) as t:
                self.assertGreater(t.picture(last).getpixel((10, 10))[2], 245)
                self.assertGreater(t.picture(first).getpixel((10, 10))[0], 245)
                key = t.put("d", agent="bot")
                t.flush()
                with self.assertRaises(KeyError):
                    t.picture(first)
                self.assertEqual(
                    t.db.execute("SELECT count(*) FROM clips").fetchone()[0], 0
                )
            with LiveTape(path, codec="zstd") as t:
                self.assertEqual(t.recall(key)["value"], "d")

    def test_cpu_codec(self):
        with (
            patch("tape.live.LiveEncoder", side_effect=AssertionError),
            LiveTape(codec="zstd", batch_size=2) as t,
        ):
            records = ["line one\nline two", {"雪": "x" * 4000}, 0, False, None]
            for v in records:
                t.put(v, agent="test", concepts=["campaign"])
            t.flush()
            self.assertEqual(t.video_batches, 0)
            self.assertEqual(
                [t.recall(i + 1)["value"] for i in range(len(records))], records
            )
            self.assertEqual(
                [h["id"] for h in t.find("campaign", after_id=2)], [3, 4, 5]
            )
            t.db.execute("UPDATE memories SET digest=zeroblob(32) WHERE id=2")
            with self.assertRaises(RuntimeError):
                t.recall(2)

    def test_correction(self):
        raw = b'{"x":123}'
        digest = sha256(raw).digest()
        damaged = np.arange(len(raw), dtype=np.uint8)
        fix = _repair(raw, damaged)
        self.assertEqual(_restore(damaged, len(raw), fix, digest), raw)
        with self.assertRaises(RuntimeError):
            _restore(damaged, len(raw), b"", digest)

    def test_clients(self):
        writer, reader = secrets.token_hex(32), secrets.token_hex(32)
        agents = {
            "local": {"token": writer, "mode": "write"},
            "remote": {"token": reader, "mode": "read"},
        }
        with (
            LiveTape(batch_size=4, max_delay=60) as t,
            SharedServer(t, agents) as server,
        ):
            thread = Thread(target=server.serve_forever)
            thread.start()

            def call(token, op, **body):
                req = Request(
                    f"http://127.0.0.1:{server.server_port}/v1/{op}",
                    json.dumps(body).encode(),
                    headers={
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    },
                )
                with urlopen(req, timeout=5) as r:
                    return json.load(r)

            try:
                for token, status, extra in [
                    (reader, 403, {}),
                    ("bad", 401, {}),
                    (writer, 400, {"agent": "fake"}),
                ]:
                    with self.assertRaises(HTTPError) as ctx:
                        call(token, "remember", value=1, **extra)
                    self.assertEqual(ctx.exception.code, status)
                nonce = secrets.token_hex()
                key = call(writer, "remember", value=nonce, concepts=["handoff"])["id"]
                self.assertEqual(
                    call(reader, "find", concept="handoff")["matches"][0]["id"], key
                )
                self.assertEqual(
                    call(reader, "find", concept="unknown")["available_concepts"],
                    ["handoff"],
                )
                self.assertEqual(call(reader, "recall", id=key)["value"], nonce)
                self.assertEqual(
                    call(reader, "recall", concept="handoff", occurrence=1)["value"],
                    nonce,
                )
                with self.assertRaises(HTTPError) as missing:
                    call(reader, "recall", concept="handoff", occurrence=2)
                self.assertEqual(missing.exception.code, 404)
                t.flush()

                def exchange(i):
                    k = call(writer, "remember", value=[nonce, i])["id"]
                    self.assertEqual(call(reader, "recall", id=k)["value"], [nonce, i])
                    return k

                with ThreadPoolExecutor(4) as pool:
                    keys = list(pool.map(exchange, range(32)))
                t.flush()
                self.assertEqual(t.batches, 9)
                for i in reversed(range(32)):
                    self.assertEqual(
                        call(reader, "recall", id=keys[i])["value"], [nonce, i]
                    )
                self.assertEqual(call(reader, "recall", id=key)["agent"], "local")
                page = call(reader, "catch_up", limit=8)
                self.assertEqual(page["records"][0]["value"], nonce)
                rest = call(reader, "catch_up", cursor=page["cursor"], limit=64)
                self.assertFalse(rest["more"])
                self.assertEqual(
                    [r["id"] for r in page["records"] + rest["records"]],
                    [key, *sorted(keys)],
                )
                with self.assertRaises(HTTPError) as error:
                    call("bad", "catch_up")
                self.assertEqual(error.exception.code, 401)
                for token, status, body in [
                    (reader, 403, {"records": [[7, "no"]]}),
                    (writer, 400, {"records": [[7, "no"]], "agent": "fake"}),
                    (writer, 400, {"records": [[7, "no"], [-1, "bad"]]}),
                    (writer, 400, {"records": [[7, "no"]] * 5}),
                    (writer, 400, {"records": [{"time_ms": 7, "value": "bad"}]}),
                ]:
                    with self.assertRaises(HTTPError) as error:
                        call(token, "remember_many", **body)
                    self.assertEqual(error.exception.code, status)
                batch = call(
                    writer,
                    "remember_many",
                    records=[[7, nonce], [6, True]],
                    concepts=["batch"],
                )
                self.assertEqual(batch["ids"], [34, 35])
                t.flush()
                records = call(reader, "catch_up", concept="batch")["records"]
                self.assertEqual(
                    [(r["agent"], r["value"]) for r in records],
                    [("local", nonce), ("local", True)],
                )
            finally:
                server.shutdown()
                thread.join()
