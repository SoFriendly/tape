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
