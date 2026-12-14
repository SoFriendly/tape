import json
from unittest import TestCase
from unittest.mock import patch

from tape.play import ACTIONS, START, play, session
from tape.video_events import VideoReader
from tape.video_memory import VideoBuffer


class VideoReportTests(TestCase):
    def setUp(self):
        with VideoBuffer() as writer:
            writer.record(START, [])
            play(writer, "  secret 🧭  ", "take coin")
            state, events = writer.recall(1)
            state["inventory"]["potion"] = 0
            writer.record(state, events * 2)
            data = b"".join(writer.snapshot())
        self.game = VideoBuffer.from_bytes(data)
        self.addCleanup(self.game.close)
        self.reader = VideoReader(self.game, ACTIONS)

    def test_exact_order_and_types(self):
        with patch("tape.video_events.qwen", side_effect=AssertionError):
            report = self.reader.ask(
                "List full inventory, exact player input and action success on turns #1 and 1."
            )
            row = {
                "turn": 1,
                "state.inventory": {"potion": 1},
                "event.player": "  secret 🧭  ",
                "event.succeeded": False,
            }
            self.assertEqual(report["answer"]["value"], [row, row])
            self.assertIs(report["answer"]["value"][0]["event.succeeded"], False)
            result = self.reader.ask("Show my inventory at ticks 2, 0 and 1?")
            self.assertEqual(
                [r["state.inventory"] for r in result["answer"]["value"]],
                [{"potion": 0}, {"potion": 1}, {"potion": 1}],
            )

    def test_reject_incomplete_requests(self):
        with patch("tape.video_events.qwen", side_effect=AssertionError):
            for phrase, status in [
                ("List action on turns 0 and 1", "unknown"),
                ("List action on turns 1 and 2", "ambiguous"),
                ("List hp on turns 1 and 3", "unknown"),
                ("List hp on turns 0-1", "invalid"),
                ("Compare hp on turns 0 and 1", "invalid"),
                ("List hp and health on turns 0 and 1", "invalid"),
            ]:
                with self.subTest(phrase=phrase):
                    answer = self.reader.ask(phrase)["answer"]
                    self.assertEqual(answer["status"], status)
                    self.assertIsNone(answer["value"])

    def test_model_selects_only_fields(self):
        question = "Show my hit points and original wording on turns 1 and 1"
        with patch(
            "tape.video_events.qwen",
            return_value=('["state.player.hp","event.player"]', 99),
        ) as model:
            report = self.reader.ask(question)
            self.assertNotIn("secret", model.call_args.args[0])
            self.assertNotIn("1 and 1", model.call_args.args[0])
            self.assertEqual(report["tokens"], 99)
            self.assertEqual(
                report["answer"]["value"][0]["event.player"], "  secret 🧭  "
            )
        for raw in [
            "no",
            "{}",
            '["event.player"]',
            '["fake","event.player"]',
            '["event.player","event.player"]',
            "[null,[]]",
        ]:
            with (
                self.subTest(raw=raw),
                patch("tape.video_events.qwen", return_value=(raw, 8)),
            ):
                self.assertEqual(
                    self.reader.ask(question)["answer"]["status"], "invalid"
                )

    def test_whole_state_and_event_lists_without_schema_scan(self):
        with (
            patch("tape.video_events.qwen", side_effect=AssertionError),
            patch.object(self.reader, "refresh", side_effect=AssertionError),
        ):
            result = self.reader.ask(
                "Show the full state and all events on turns 2, 0, 2 and 1"
            )
            self.assertEqual(result["tokens"], 0)
            expected = [
                {
                    "turn": i,
                    "state": self.game.recall(i)[0],
                    "events": self.game.recall(i)[1],
                }
                for i in (2, 0, 2, 1)
            ]
            self.assertEqual(result["answer"]["value"], expected)
            result["answer"]["value"][0]["events"].clear()
            self.assertEqual(result["answer"]["value"][2], expected[2])
            for t in (0, 1, 2):
                self.assertEqual(
                    self.reader.ask(f"What happened on turn {t}?")["answer"]["value"],
                    [{"turn": t, "events": self.game.recall(t)[1]}],
                )

    def test_ordered_event_selection(self):
        with VideoBuffer() as game:
            events = [{"detail": [None, 0, False, "🧭\n"]}, {"detail": "other"}, None]
            game.record(START, events)
            reader = VideoReader(game, ACTIONS)
            with patch("tape.video_events.qwen", side_effect=AssertionError):
                result = reader.ask(
                    "Show the first event, event #2, last event, player state and world state at tick #0"
                )
                self.assertEqual(
                    result["answer"]["value"],
                    [
                        {
                            "turn": 0,
                            "events.1": events[0],
                            "events.2": events[1],
                            "events.last": None,
                            "state.player": START["player"],
                            "state.world": START["world"],
                        }
                    ],
                )
                for query, status in [
                    ("event #4", "unknown"),
                    ("event #0", "invalid"),
                    ("first event and event 1", "invalid"),
                    ("every event except the last", "invalid"),
                    ("all events and action", "ambiguous"),
                ]:
                    reply = reader.ask(f"List {query} on turn 0")["answer"]
                    self.assertEqual(reply["status"], status, query)
                    self.assertIsNone(reply["value"])

    def test_mixed_model_prompt_omits_events(self):
        with patch(
            "tape.video_events.qwen", return_value=('["state.player.hp"]', 14)
        ) as model:
            report = self.reader.ask("Show my hit points and every event at turn 2")
            prompt = model.call_args.args[0]
            self.assertNotIn("secret", prompt)
            self.assertNotIn("every event", prompt)
            self.assertIn("hit points", prompt)
            self.assertEqual(
                report["answer"]["value"][0]["events"], self.game.recall(2)[1]
            )
            self.assertEqual(report["tokens"], 14)

    def test_session(self):
        with (
            patch(
                "builtins.input",
                side_effect=["/ask Where was I on turns 2 and 0?", "/quit"],
            ),
            patch("builtins.print") as output,
        ):
            session(self.game, self.reader)
        records = [
            json.loads(c.args[0])
            for c in output.call_args_list
            if c.args and str(c.args[0]).startswith("{")
        ]
        self.assertEqual([r["turn"] for r in records], [2, 0])
        self.assertEqual(len(self.game.rows), 3)
