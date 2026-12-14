import json
from unittest import TestCase
from unittest.mock import patch

from tape.campaign import Campaign
from tape.recall import Reader


class SearchTests(TestCase):
    def setUp(self):
        self.game = Campaign()
        self.game.record({"hp": 3}, [{"npc": "Ari", "message": "secret"}])
        self.game.record(
            {"hp": 5},
            [{"npc": "Briar", "message": "other"}, {"npc": "Ari", "message": "new"}],
        )
        self.reader = Reader(self.game)
        self.query = {
            "field": "state.hp",
            "terms": ["Ari"],
            "which": "first",
            "offset": 0,
        }

    def test_fenced_plan(self):
        reply = (
            "```json\n"
            + json.dumps(self.query)
            + "\n```\nThe first event mentions Ari."
        )
        with patch("tape.recall.qwen", return_value=(reply, 12)) as model:
            result = self.reader.ask("What was my hp when I first met Ari?")
        self.assertEqual(result["answer"]["value"], 3)
        self.assertEqual(model.call_count, 1)

    def test_ambiguous_or_invalid_fences(self):
        valid = "```json\n" + json.dumps(self.query) + "\n```"
        invalid = "```json\n" + json.dumps({**self.query, "offset": 37}) + "\n```"
        for reply in (
            valid + "\n" + valid,
            valid + "\n" + json.dumps(self.query),
            invalid,
        ):
            with patch("tape.recall.qwen", return_value=(reply, 12)):
                self.assertEqual(
                    self.reader.ask("What was my hp when I first met Ari?")["answer"][
                        "status"
                    ],
                    "invalid",
                )

    def test_no_wrap(self):
        self.assertEqual(
            self.reader.lookup(self.query | {"offset": -1}).status, "unknown"
        )
        self.assertEqual(
            self.reader.lookup(self.query | {"which": "last", "offset": 1}).status,
            "unknown",
        )

    def test_ambiguous(self):
        self.assertEqual(
            self.reader.lookup(self.query | {"which": "unique"}).status, "ambiguous"
        )
        self.assertEqual(
            self.reader.lookup(self.query | {"terms": ["Ar"]}).status, "unknown"
        )

    def test_update(self):
        self.assertEqual(self.reader.lookup(self.query | {"which": "last"}).value, 5)
        self.game.record({"hp": 7}, [{"npc": "Ari"}])
        self.assertEqual(self.reader.lookup(self.query | {"which": "last"}).value, 7)
        self.assertEqual(
            self.reader.lookup(
                self.query | {"which": "second", "field": "event.message"}
            ).value,
            "new",
        )

    def test_untrusted_model(self):
        for p in [
            None,
            {},
            self.query | {"offset": True},
            self.query | {"which": "delete"},
            self.query | {"field": "other"},
            self.query | {"terms": [""]},
        ]:
            self.assertEqual(self.reader.lookup(p).status, "invalid")

    @patch("tape.recall.qwen")
    def test_no_answer_in_prompt(self, qwen):
        qwen.return_value = (
            '{"field":"event.message","terms":["Ari"],"which":"first","offset":0}',
            100,
        )
        result = self.reader.ask("What did Ari say the first time?")
        self.assertEqual(result["answer"]["value"], "secret")
        self.assertNotIn("secret", qwen.call_args.args[0])
        self.assertNotIn("Briar", qwen.call_args.args[0])

    @patch("tape.recall.qwen")
    def test_conflicting_time_replans_without_reading_values(self, model):
        model.side_effect = [
            ('{"field":"state.hp","terms":[],"which":"current","offset":0}', 80),
            ('{"field":"state.hp","terms":["Ari"],"which":"first","offset":0}', 100),
        ]
        result = self.reader.ask("What was my HP when Ari first visited?")
        self.assertEqual(result["answer"]["value"], 3)
        self.assertEqual(result["tokens"], 180)
        self.assertNotIn("secret", model.call_args.args[0])

    @patch("tape.recall.qwen")
    def test_persistent_time_conflict_abstains(self, model):
        model.return_value = (
            '{"field":"state.hp","terms":[],"which":"current","offset":0}',
            80,
        )
        result = self.reader.ask("What was my HP before Ari arrived?")
        self.assertEqual(result["answer"]["status"], "invalid")
        self.assertIsNone(result["answer"]["value"])
