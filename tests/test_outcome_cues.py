from unittest import TestCase

from tape.outcome_cues import evidence


class OutcomeCues(TestCase):
    def test_verbatim_mixed(self):
        self.assertEqual(
            evidence("Much BETTER but the menu got slower."),
            {"improvement": "Much BETTER", "regression": "the menu got slower"},
        )
        self.assertEqual(
            evidence("Any updates? It looks good but still broken."),
            {"praise": "It looks good", "problem": "still broken"},
        )
        self.assertEqual(
            evidence("Correction. It isn't a regression."),
            {"correction": "Correction"},
        )
        self.assertEqual(
            evidence("It's not a regression"),
            {"correction": "It's not a regression"},
        )
        self.assertEqual(evidence("No improvement"), {"unchanged": "No improvement"})
        self.assertEqual(evidence("It didn't work."), {"problem": "It didn't work"})

    def test_paraphrases_without_literal_keywords(self):
        self.assertIn("regression", evidence("The animation feels super laggy now."))
        self.assertIn("improvement", evidence("Way snappier after that change."))
        self.assertIn(
            "correction", evidence("Ignore what I said earlier, it wasn't a bug.")
        )
        self.assertIn("unchanged", evidence("Zero visual delta from v1."))

    def test_abstain(self):
        for text in [
            "Would this make it better?",
            "Does it look worse",
            "It wasn't fixed",
            "It shouldn't be slower",
            "This might be a regression",
            "I want faster rendering",
            "Please check for a regression",
            "If fixed, try again",
            "Not worse",
            "No regression",
            "without improvement",
            "It never worked",
            "> worse",
            "He said “it worked”",
            "I wish it worked",
            "I don't think it's better",
            "Not a false alarm",
        ]:
            with self.subTest(text=text):
                self.assertFalse(evidence(text))
