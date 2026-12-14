from unittest import TestCase

from tape.outcome_cues import evidence


class OutcomeCues(TestCase):
    def test_verbatim_mixed(self):
        self.assertEqual(
            evidence("Much BETTER but the menu got slower."),
            {"improvement": "BETTER", "regression": "slower"},
        )
        self.assertEqual(
            evidence("Any updates? It looks good but still broken."),
            {"praise": "looks good", "problem": "still broken"},
        )
        self.assertEqual(
            evidence("Correction. It isn't a regression."), {"correction": "Correction"}
        )
        self.assertEqual(
            evidence("It's not a regression"), {"correction": "not a regression"}
        )
        self.assertEqual(evidence("No improvement"), {"unchanged": "No improvement"})
        self.assertEqual(evidence("It didn't work."), {"problem": "didn't work"})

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
