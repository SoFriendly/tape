from unittest import TestCase
from unittest.mock import Mock, patch

from tape.play import ACTIONS, START, session
from tape.video_events import VideoReader
from tape.video_memory import VideoBuffer
from tape.video_recall import remember, revise_description


class ParaphraseTests(TestCase):
    def setUp(self):
        self.game = self.enterContext(VideoBuffer(staged=True))
        self.reader = VideoReader(self.game, ACTIONS)
        self.game.record(
            START,
            [
                {
                    "player": "I watched a sparrow.",
                    "outcome": "The doctor gave me a cure.",
                },
                {
                    "player": "I gave the doctor a cure.",
                    "outcome": "sealed",
                    "succeeded": False,
                },
            ],
        )
        self.query = "I handed a physician the antidote"

    def test_model_sees_messages_only_and_cannot_set_state(self):
        model = Mock(side_effect=[('["doctor","cure"]', 5), ("[0]", 7)])
        result = remember(self.reader, self.query, model)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["tokens"], 12)
        (hit,) = result["matches"]
        self.assertEqual((hit["turn"], hit["position"]), (0, 1))
        self.assertEqual(hit["event"], self.game[0][1][1])
        self.assertEqual(hit["state"], START)
        self.assertNotIn("doctor", model.call_args_list[0].args[0])
        prompt = model.call_args.args[0]
        for word in ("sparrow", "inventory", "sealed", "succeeded"):
            self.assertNotIn(word, prompt)
        hit["state"].clear()
        self.assertEqual(self.game[0][0], START)

    def test_bad_keywords_retry_once(self):
        model = Mock(side_effect=[("not json", 3), ('["doctor"]', 4), ("[0]", 5)])
        result = remember(self.reader, self.query, model)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["tokens"], 12)
        self.assertEqual(result["retries"], 1)
        model = Mock(return_value=('{"invented": true}', 1))
        result = remember(self.reader, self.query, model)
        self.assertEqual(result["status"], "invalid")
        self.assertEqual(model.call_count, 2)
        self.assertEqual(result["matches"], [])

    def test_bounded_review_and_rare_terms(self):
        for i in range(30):
            self.game.record(START, [{"player": f"The physician arrived at {i}"}])
        self.game.record(START, [{"player": "The physician brought an antidote."}])
        model = Mock(side_effect=[("[]", 2), ("[0]", 3)])
        result = remember(self.reader, self.query, model)
        self.assertEqual(result["candidates"], 31)
        self.assertEqual(result["reviewed"], 6)
        self.assertEqual(result["matches"][0]["turn"], 31)

    def test_long_text_not_sent_or_claimed(self):
        self.game.record(START, [{"player": "hidden " * 200 + "cardinal"}])
        model = Mock(return_value=("[]", 5))
        result = remember(self.reader, "cardinal", model)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reviewed"], 0)
        self.assertEqual(model.call_count, 1)

    def test_invalid_ids_and_non_matches(self):
        for reply in ("[true]", "[0,0]", "[0,1]", "[-1]", '{"turn":0}', "nonsense"):
            model = Mock(side_effect=[('["doctor"]', 5), (reply, 7)])
            self.assertEqual(
                remember(self.reader, self.query, model)["status"], "invalid"
            )
        model = Mock(side_effect=[('["doctor"]', 5), ("[]", 7)])
        self.assertEqual(remember(self.reader, self.query, model)["status"], "unknown")
        self.assertEqual(
            remember(self.reader, "nightingale", lambda _: ("[]", 2))["status"],
            "unknown",
        )

    def test_duplicate_and_append_after_filter(self):
        for i in range(63):
            self.game.record(START, [])
        self.reader.ask('When did I mention "missing"?')
        self.game.record(START, [{"player": "I visited the doctor."}])
        model = Mock(side_effect=[('["doctor"]', 5), ("[1,0]", 7)])
        result = remember(self.reader, self.query, model)
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual(sorted(v["turn"] for v in result["matches"]), [0, 64])

    def test_changed_campaign(self):
        def change(prompt):
            if "Messages " in prompt:
                self.game.record(START, [])
                return "[0]", 3
            return '["doctor"]', 3

        self.assertEqual(remember(self.reader, self.query, change)["status"], "stale")

    def test_cli_read_only(self):
        with (
            patch("builtins.input", side_effect=["/remember " + self.query, "/quit"]),
            patch("builtins.print") as output,
            patch(
                "tape.video_events.qwen", side_effect=[('["doctor"]', 2), ("[0]", 2)]
            ),
            patch("tape.play.interpret", side_effect=AssertionError),
        ):
            session(self.game, self.reader)
        self.assertIn("Possible match at turn 0, event 1", str(output.call_args_list))
        self.assertEqual(len(self.game), 1)

    def test_long_message_excerpt_and_complete_event(self):
        text = (
            "SIGNATURE-123\n"
            + "Snow fell. " * 140
            + "I gave the doctor a cure. Actually, that was only a dream. "
            + "Snow fell. " * 150
        )
        event = {"player": text, "outcome": "private", "succeeded": False}
        self.game.record(START, [event])
        model = Mock(side_effect=[('["doctor","cure"]', 3), ("[1]", 7)])
        result = remember(self.reader, self.query, model)
        (hit,) = result["matches"]
        left, right = hit["review_span"]
        excerpt = text[left:right]
        self.assertIn("Actually, that was only a dream.", excerpt)
        self.assertLessEqual(len(excerpt), 768)
        prompt = model.call_args.args[0]
        self.assertIn(excerpt, prompt)
        self.assertNotIn("SIGNATURE", prompt)
        self.assertNotIn("private", prompt)
        self.assertEqual(hit["event"], event)
        self.assertEqual(hit["state"], START)

    def test_unreviewable_messages_do_not_crowd_out_shorter_hit(self):
        for _ in range(9):
            self.game.record(START, [{"player": "mist " * 300 + "northern cardinal"}])
        self.game.record(START, [{"player": "I saw a cardinal."}])
        model = Mock(side_effect=[("[]", 1), ("[0]", 1)])
        result = remember(self.reader, "northern cardinal", model)
        self.assertEqual(result["candidates"], 10)
        self.assertEqual(result["reviewed"], 1)
        self.assertEqual(result["matches"][0]["turn"], 10)

    def test_last_line_and_unicode_offsets(self):
        text = "🧭" * 900 + "\r\nI took the cafe\u0301 ledger"
        self.game.record(START, [{"player": text}])
        model = Mock(side_effect=[("[]", 1), ("[0]", 1)])
        hit = remember(self.reader, "café", model)["matches"][0]
        self.assertEqual(hit["review_span"], [902, len(text)])
        self.assertEqual(hit["event"]["player"], text)

    def test_distant_correction_and_evidence(self):
        text = (
            "PRIVATE-SIGNATURE\n"
            + "Snow fell. " * 150
            + "I handed a physician the antidote. "
            + "Snow fell. " * 100
            + "Correction to my description. The vial was green."
        )
        self.game.record(START, [{"player": text}])
        model = Mock(side_effect=[("[]", 1), ("[0]", 1)])
        hit = remember(self.reader, self.query, model)["matches"][0]
        snippets = [text[a:b] for a, b in hit["review_spans"]]
        self.assertEqual(len(snippets), 2)
        self.assertIn(self.query, snippets[0])
        self.assertIn("The vial was green.", snippets[1])
        self.assertLessEqual(sum(map(len, snippets)), 768)
        prompt = model.call_args.args[0]
        for snippet in snippets:
            self.assertIn(snippet, prompt)
        self.assertNotIn("PRIVATE-SIGNATURE", prompt)
        self.assertEqual(hit["event"]["player"], text)

    def test_oversized_revision_does_not_displace_other_matches(self):
        text = (
            "I handed a physician the antidote. "
            + "Snow fell. " * 100
            + "I retract "
            + "all " * 220
            + "of it."
        )
        for _ in range(7):
            self.game.record(START, [{"player": text}])
        self.game.record(START, [{"player": "I handed a physician the antidote."}])
        model = Mock(side_effect=[("[]", 1), ("[0]", 1)])
        result = remember(self.reader, self.query, model)
        self.assertEqual(result["candidates"], 8)
        self.assertEqual(result["reviewed"], 1)
        self.assertEqual(result["matches"][0]["turn"], 8)

    def test_retraction_in_prompt_even_when_it_shares_no_query_words(self):
        text = (
            "I handed a physician the antidote. "
            + "Snow fell. " * 150
            + "I lied. It never happened."
        )
        self.game.record(START, [{"player": text}])
        model = Mock(side_effect=[("[]", 1), ("[]", 1)])
        result = remember(self.reader, self.query, model)
        self.assertEqual(result["status"], "unknown")
        self.assertIn("I lied.", model.call_args.args[0])
        self.assertIn("It never happened.", model.call_args.args[0])

    def test_withdrawal_and_reinstatement_in_session(self):
        rejection = "  I take back what I said on turn #0, event 1.  "
        restore = "I stand by my statement from turn 0 event 1!"

        def enter(*lines):
            with (
                patch("builtins.input", side_effect=[*lines, "/quit"]),
                patch("builtins.print"),
                patch("tape.play.qwen", side_effect=AssertionError),
            ):
                session(self.game, self.reader)

        enter(
            "I retract what I said on turn 0.",
            "I retract what I said on turn 99.",
            rejection,
        )
        self.assertEqual(len(self.game), 2)
        self.assertEqual(self.game[1][0], START)
        self.assertEqual(self.game[1][1][0]["player"], rejection)

        def lookup():
            model = Mock(side_effect=[('["doctor"]', 3), ("[0]", 5)])
            result = remember(self.reader, self.query, model)
            self.assertNotIn("take back", model.call_args.args[0])
            return result

        result = lookup()
        self.assertEqual(result["status"], "retracted")
        self.assertEqual(result["matches"], [])
        (hit,) = result["withdrawn"]
        self.assertEqual(hit["event"], self.game[0][1][1])
        self.assertFalse(hit["event"]["succeeded"])
        self.assertEqual(hit["revisions"][0]["event"], self.game[1][1][0])
        enter("I retract what I said on turn 1.", restore)
        self.assertEqual(len(self.game), 3)
        self.assertEqual(self.game[2][0], START)
        result = lookup()
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(
            [r["stands"] for r in result["matches"][0]["revisions"]], [False, True]
        )

    def test_retract_only_one_of_two_matches(self):
        self.game.record(START, [{"player": "I gave the doctor a cure."}])
        with (
            patch(
                "builtins.input",
                side_effect=["I retract what I said on turn 1.", "/quit"],
            ),
            patch("builtins.print"),
        ):
            session(self.game, self.reader)
        model = Mock(side_effect=[('["doctor"]', 1), ("[0,1]", 2)])
        result = remember(self.reader, self.query, model)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["matches"][0]["turn"], 0)
        self.assertEqual(result["withdrawn"][0]["turn"], 1)
        self.assertEqual(
            self.reader.quote_index.find(self.game, "gave the doctor", "count"),
            ("ok", 2),
        )

    def test_unlinked_and_invalid_references(self):
        text = "I retract my statement from turn 0, event 1."
        event = {
            "action": "retract",
            "source_turn": 0,
            "source_event": 1,
            "succeeded": True,
            "player": text,
        }
        for change in (
            {"source_turn": 5},
            {"source_event": 0},
            {"action": "look"},
            {"succeeded": False},
            {"player": text + " Just kidding."},
            {"player": "I retract what I said on turn 0."},
        ):
            self.game.record(START, [{**event, **change}])
        result = remember(
            self.reader, self.query, Mock(side_effect=[('["doctor"]', 2), ("[0]", 3)])
        )
        self.assertEqual(result["status"], "candidate")
        self.assertNotIn("revisions", result["matches"][0])

    def test_description_confirmation_and_verbatim_revision(self):
        text = "  I take back what I said about giving a physician the antidote.  "
        with (
            patch("builtins.input", side_effect=[text, "y", "/quit"]) as entered,
            patch("builtins.print"),
            patch(
                "tape.video_events.qwen", side_effect=[('["doctor"]', 3), ("[0]", 4)]
            ),
        ):
            session(self.game, self.reader)
        prompt = entered.call_args_list[1].args[0]
        self.assertIn("turn 0, event 1", prompt)
        self.assertIn("I gave the doctor a cure.", prompt)
        self.assertNotIn("sealed", prompt)
        self.assertEqual(self.game[1][0], START)
        revision = self.game[1][1][0]
        self.assertEqual(revision["player"], text)
        self.assertEqual(revision["source_event"], 1)
        self.assertEqual(len(revision["confirmed_digest"]), 64)
        response = remember(
            self.reader, self.query, Mock(side_effect=[('["doctor"]', 3), ("[0]", 4)])
        )
        self.assertEqual(response["status"], "retracted")
        self.assertEqual(response["withdrawn"][0]["event"], self.game[0][1][1])

    def test_description_rejects_stale_and_declined(self):
        text = "I retract my statement that " + self.query

        def advance(prompt):
            self.game.record(START, [])
            return "y"

        for confirm, status in [(lambda _: "no", "declined"), (advance, "stale")]:
            with patch(
                "tape.video_events.qwen", side_effect=[('["doctor"]', 3), ("[0]", 4)]
            ):
                response = revise_description(self.reader, text, confirm)
            self.assertEqual(response["status"], status)
        self.assertEqual(len(self.game), 2)
        self.assertEqual(self.game[1][1], [])

    def test_description_mixed_withdrawn_and_active_is_ambiguous(self):
        self.game.record(START, [{"player": "I gave the doctor a cure."}])
        with (
            patch(
                "builtins.input",
                side_effect=["I retract my statement from turn 1.", "/quit"],
            ),
            patch("builtins.print"),
        ):
            session(self.game, self.reader)
        confirm = Mock(side_effect=AssertionError)
        with patch(
            "tape.video_events.qwen", side_effect=[('["doctor"]', 3), ("[0,1]", 4)]
        ):
            result = revise_description(
                self.reader, "I stand by my statement that " + self.query, confirm
            )
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual(sorted(result["targets"]), [[0, 1], [1, 0]])
        self.assertEqual(len(self.game), 3)

    def test_description_bad_fingerprint(self):
        self.game.record(
            START,
            [
                {
                    "player": "I retract my statement that " + self.query,
                    "action": "retract",
                    "source_turn": 0,
                    "source_event": 1,
                    "confirmed_digest": "0" * 64,
                    "succeeded": True,
                }
            ],
        )
        result = remember(
            self.reader, self.query, Mock(side_effect=[('["doctor"]', 3), ("[0]", 4)])
        )
        self.assertEqual(result["status"], "invalid")
        self.assertEqual(result["matches"], [])

    def test_description_unavailable(self):
        with patch("tape.video_events.qwen", side_effect=OSError):
            result = revise_description(
                self.reader,
                "I retract my statement that " + self.query,
                Mock(side_effect=AssertionError),
            )
        self.assertEqual(result["status"], "lookup failed")
        self.assertEqual(len(self.game), 1)
