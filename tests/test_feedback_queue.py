from unittest import TestCase

from tape.feedback_queue import priority, signals


class FeedbackQueue(TestCase):
    def test_priority_uses_only_user_cues_and_images(self):
        raw = {
            "speaker": "user",
            "label": "feedback",
            "quote": "The playback looks better.",
        }
        illustrated = raw | {"image_context": {"distinct": 2}}
        self.assertGreater(priority(signals(illustrated)), priority(signals(raw)))
        self.assertGreater(
            priority(signals(raw)),
            priority(
                signals(
                    {
                        "speaker": "user",
                        "label": None,
                        "quote": "Here it is.",
                        "images": 1,
                    }
                )
            ),
        )
        self.assertEqual(signals(illustrated | {"speaker": "assistant"}), ())
        self.assertEqual(
            signals(raw),
            signals(
                raw
                | {
                    "cited_by": [{}],
                    "mentions": {"topic": ["sound"]},
                    "artifact_context": {"id": "record"},
                }
            ),
        )
