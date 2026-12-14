from unittest import TestCase

from tape.review_links import ReviewLinks


class ReplyCitations(TestCase):
    def test_exact_role_and_digest(self):
        card = {
            "id": "trial",
            "device": "d",
            "controller": "c",
            "sdk_commit": None,
            "sdk_link": "unknown",
            "topic": "display",
            "observation": "darker",
            "limits": "single trial",
            "sources": ["a"],
        }
        ref = {
            "speaker": "assistant",
            "session": "s",
            "agent": "codex",
            "line": 3,
            "sha256": "valid",
        }
        links = ReviewLinks({"findings": [card], "sources": {"a": ref}, "aliases": {}})
        self.assertFalse(links.citations)
        for role, digest, enabled, turn in [
            ("user", "valid", True, 2),
            ("assistant", "changed", True, 2),
            ("assistant", "valid", False, 2),
            ("assistant", "valid", True, 1),
            ("assistant", "valid", True, 2),
        ]:
            hit = {
                "source": {"agent": "codex", "session": "s", "turn": turn},
                "speaker": role,
                "quote": "Example.",
            }
            links.enrich(hit, digest, assistant=enabled)
            self.assertEqual(
                "cited_by" in hit,
                role == "assistant" and digest == "valid" and enabled and turn == 2,
            )
