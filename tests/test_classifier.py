from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import classifier
from tape.auto_recall import context
from tape.recorder import session
from tape.statements import extract


class LocalClassifierTests(TestCase):
    def test_weights_and_heads_available(self):
        self.assertTrue(classifier.available())
        self.assertLess(classifier.WEIGHTS_PATH.stat().st_size, 64 * 1024)

    def test_natural_statement_capture(self):
        hit = extract("Let's stick with Postgres for reporting.")
        self.assertIsNotNone(hit)
        subject, fields = hit
        self.assertEqual(subject, "statement.decision.reporting")
        self.assertEqual(fields["decision"], "Let's stick with Postgres for reporting.")

    def test_semantic_recall_across_paraphrases(self):
        with TemporaryDirectory() as root, session(root, "sem") as r:
            r.append("user", "I always use Postgres instead of SQLite for analytics.")
            reply = context(
                r.memory,
                "Which database should we pick for reporting?",
                len(r.memory),
            )
            self.assertIn("Postgres", reply)

    def test_observation_location_and_retraction_paraphrases(self):
        from tape.auto_attempts import is_observation
        from tape.corrections import _edit
        from tape.location_checks import target

        self.assertTrue(is_observation("The animation feels super laggy now"))
        self.assertFalse(is_observation("Could this be a regression?"))
        self.assertEqual(
            target("Power cycle the workbench", ["workbench"]),
            "statement.occupant.workbench",
        )
        choice = _edit("Forget my earlier preference about shipping updates.")
        self.assertIsNotNone(choice)
        self.assertEqual(choice.subject, "statement.preference.shipping_updates")
        self.assertIsNone(choice.value)
