from tempfile import TemporaryDirectory
from unittest import TestCase

from tape import Personal


class TestPersonal(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.memory = Personal(self.root, "dispatch")

    def write(self, stamp, state, subject="order_42"):
        self.memory.observe(
            subject,
            state,
            agent="agent-a",
            session_id="opaque",
            turn=stamp,
            timestamp=stamp,
        )

    def test_corrected_and_late(self):
        self.write(2, {"delivery_window": "13–15", "internal": "private"})
        self.write(1, {"delivery_window": "9–11"})
        peer = Personal(self.root, "dispatch")
        q = "What is the delivery window for order 42?"
        self.assertEqual(peer.evidence(q)["source"]["turn"], 2)
        self.assertEqual(peer.evidence(q, at=1)["value"], "9–11")
        self.assertIn("13–15", peer.context(q))
        self.assertNotIn('private"', peer.context(q))
        self.assertFalse(Personal(self.root, "different").context(q))
        self.write(3, {})
        self.assertFalse(peer.context(q))

    def test_quiet(self):
        self.write(1, {"status": "pending"})
        self.write(1, {"status": "ready"})
        self.assertFalse(self.memory.context("order 42 status?"))
        self.write(2, {"status": "API key: secret"})
        self.assertFalse(self.memory.context("order 42 status?"))
        self.write(3, {"status": "ok"})
        self.write(4, {"status": "ok"}, "order_43")
        for q in (
            "order 42 status before",
            "order 42 and order 43 status",
            "order 43",
            "status",
        ):
            self.assertFalse(self.memory.context(q))

    def test_fresh_process(self):
        import subprocess
        import sys
        from pathlib import Path

        from tape import Memory

        with Memory(Path(self.root) / "first.cart") as m:
            host = self.memory.recorder(
                m,
                agent="first",
                session_id="session1",
                subjects={"dispatch": "order_42"},
            )
            for tool, value, status in (
                ("dispatch", "morning", "ok"),
                ("dispatch", "evening", "ok"),
                ("dispatch", "bad", "failed"),
                ("other", "private", "ok"),
            ):
                host.on_tool(
                    tool,
                    {"event": "changed", "state": {"window": value}},
                    status=status,
                    timestamp=len(m),
                )
        code = """import sys
from pathlib import Path
from tape import Memory, Personal
with Memory(Path(sys.argv[1])/'second.cart') as m:
    host=Personal(sys.argv[1],'dispatch').recorder(m,agent='second',session_id='session2')
    assert not host.on_user("Change order 42 window")
    print(host.on_user("What is the window for order 42?"))
"""
        result = subprocess.check_output(
            [sys.executable, "-c", code, self.root], text=True
        )
        self.assertIn("evening", result)
        self.assertIn('"turn": 1', result)
        for word in ['"morning"', '"bad"', '"private"']:
            self.assertNotIn(word, result)
