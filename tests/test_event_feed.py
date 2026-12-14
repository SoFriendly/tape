import unittest

from tape import LiveTape
from tape.event_feed import ask_event, entry, resolve


class TestEventFeed(unittest.TestCase):
    def test_same_tick_and_author(self):
        old = {"items": [], "gold": 10, "flag": 1}
        mid = {"items": ["map"], "gold": 8, "flag": True}
        final = {"items": ["map", "key"], "gold": 3, "flag": True}
        first = entry("story", 7, old, mid, {"type": "buy"}, "map")
        second = entry("story", 7, mid, final, {"type": "buy"}, "key")
        mid["items"].clear()
        with LiveTape(codec="zstd", max_segments=None) as tape:
            tape.put(agent="sim", **first)
            tape.put(agent="sim", **second)
            tape.flush()
            self.assertIs(
                type(
                    resolve(tape, "story", "sim", "buy", 1, "flag", "before")["value"]
                ),
                int,
            )
            self.assertEqual(
                resolve(tape, "story", "sim", "buy", None, "items", "before")["value"],
                ["map"],
            )
            self.assertEqual(
                resolve(tape, "story", "sim", "buy", 2, "items", "after")["value"],
                ["map", "key"],
            )
            self.assertEqual(
                resolve(tape, "story", "sim", "buy", 1, "gold", "after")["value"], 8
            )
            with self.assertRaises(KeyError):
                resolve(tape, "story", "other", "buy", 1, "gold", "after")
            with self.assertRaises(KeyError):
                resolve(tape, "story", "sim", "buy", 3, "gold", "after")

            def ask(question):
                return ask_event(
                    tape,
                    "story",
                    "sim",
                    question,
                    fields=["gold"],
                    actions=["buy"],
                    model=lambda _: ("gold buy", 12),
                )

            result, tokens = ask(
                "How many coins did I have before the second purchase?"
            )
            self.assertEqual((result["value"], tokens), (8, 12))
            result, tokens = ask("What gold after the first buy?")
            self.assertEqual((result["value"], tokens), (8, 0))
            for q in (
                "Gold before buying?",
                "Gold before and after my first purchase?",
                "Gold after first or second purchase?",
            ):
                with self.assertRaises(ValueError):
                    ask(q)

    def test_batch_validation(self):
        with LiveTape(codec="zstd") as tape:
            pairs = [(0, {"a": 1}), (0, {"a": 2})]
            for tags in [[["a"]], [["a"], [""]], [["a"], [str(i) for i in range(32)]]]:
                with self.assertRaises(ValueError):
                    tape.put_many(
                        pairs, agent="sim", concepts=["all"], record_concepts=tags
                    )
                self.assertEqual(tape.find(), [])
            ids = tape.put_many(
                pairs,
                agent="sim",
                concepts=["all"],
                record_concepts=[["A", "all"], ["b"]],
            )
            self.assertEqual(tape.recall(concept="a")["id"], ids[0])
            self.assertEqual(tape.recall(concept="b")["id"], ids[1])
            self.assertEqual(len(tape.find(concept="all")), 2)

    def test_outcome_order_and_late_unlabelled_event(self):
        with LiveTape(codec="zstd", max_segments=None) as tape:

            def record(tick, success, author="world"):
                return tape.put(
                    agent=author,
                    **entry(
                        "quest",
                        tick,
                        {"gold": 8},
                        {"gold": 8},
                        {"type": "buy"},
                        "result",
                        success=success,
                    ),
                )

            def lookup(success, rank=1):
                return resolve(
                    tape,
                    "quest",
                    "world",
                    "buy",
                    rank,
                    "gold",
                    "after",
                    success=success,
                )["id"]

            record(1, None, "other")
            failed = record(5, False)
            first = record(5, True)
            self.assertEqual(lookup(False), failed)
            self.assertEqual(lookup(True), first)
            earlier = record(2, True)
            self.assertEqual(lookup(True), earlier)
            self.assertEqual(lookup(True, 2), first)
            self.assertEqual(lookup(True, None), first)
            record(1, None)
            with self.assertRaises(ValueError):
                lookup(True)
            self.assertEqual(lookup(None, 2), earlier)

    def test_outcome_questions(self):
        with LiveTape(codec="zstd", max_segments=None) as tape:
            for tick, success in enumerate([False, True, False, True]):
                tape.put(
                    agent="world",
                    **entry(
                        "quest",
                        tick,
                        {"gold": 8},
                        {"gold": 8},
                        {"type": "buy"},
                        "result",
                        success=success,
                    ),
                )

            def ask(question):
                return ask_event(
                    tape,
                    "quest",
                    "world",
                    question,
                    fields=["gold"],
                    actions=["buy"],
                    model=lambda _: ("gold buy", 10),
                )[0]["tick"]

            self.assertEqual(ask("Gold before the second successful buy?"), 3)
            record, tokens = ask_event(
                tape,
                "quest",
                "world",
                "How much gold did I have after my second failed purchase?",
                fields=["gold"],
                actions=["buy"],
                model=lambda _: self.fail("Unexpected model call"),
            )
            self.assertEqual((record["tick"], tokens), (2, 0))
            self.assertEqual(ask("Gold before the last failed purchase?"), 2)
            self.assertEqual(ask("Gold after my first unsuccessful purchase?"), 0)
            with self.assertRaises(KeyError):
                ask("Gold after my third successful purchase?")
            for text in (
                "before first failed or successful purchase",
                "after my first purchase that was not successful",
            ):
                with self.assertRaises(ValueError):
                    ask(text)

    def test_pruning_and_conflicting_labels(self):
        with LiveTape(codec="zstd", max_segments=1, batch_size=1) as tape:
            row = entry(
                "quest",
                1,
                {"gold": 8},
                {"gold": 8},
                {"type": "buy"},
                "ok",
                success=True,
            )
            row["concepts"].append("quest:buy:fail")
            tape.put(agent="world", **row)
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                resolve(tape, "quest", "world", "buy", 1, "gold", "after", success=True)
            tape.flush()
            row["concepts"].pop()
            tape.put(agent="world", **row)
            tape.flush()
            with self.assertRaisesRegex(ValueError, "pruned"):
                resolve(tape, "quest", "world", "buy", 1, "gold", "after", success=True)

    def test_target_before_rank(self):
        with LiveTape(codec="zstd", max_segments=None) as tape:

            def put(tick, name, ok, writer="world", kind="buy"):
                action = {"type": kind}
                if name:
                    action["item"] = name
                return tape.put(
                    agent=writer,
                    **entry(
                        "quest",
                        tick,
                        {"gold": tick},
                        {"gold": tick},
                        action,
                        "result",
                        success=ok,
                    ),
                )

            def ask(q, model=lambda _: ("gold buy", 5)):
                return ask_event(
                    tape,
                    "quest",
                    "world",
                    q,
                    fields=["gold"],
                    actions=["buy", "use_item"],
                    model=model,
                )[0]["id"]

            put(0, "rope", True, writer="other")
            put(0, "rope", True, kind="use_item")
            put(1, "rope", True)
            put(2, "rope", False)
            potion = put(2, "health_potion", True)
            rope = put(3, "rope", True)
            self.assertEqual(ask("Gold after my second successful purchase?"), potion)
            self.assertEqual(
                ask("Gold after my second successful rope purchase?"), rope
            )
            self.assertEqual(
                ask("How many coins before my first purchase of a health potion?"),
                potion,
            )
            with self.assertRaises(KeyError):
                ask("Gold after my first torch purchase?")
            with self.assertRaises(ValueError):
                ask("Gold after my first rope or torch purchase?")
            with self.assertRaises(ValueError):
                ask(
                    "Which coins before my second rope purchase?",
                    lambda _: ("gold use_item", 5),
                )
            late = put(1, "rope", True)
            self.assertEqual(
                ask("Gold after my second successful purchase of rope?"), late
            )
            put(0, None, True)
            with self.assertRaisesRegex(ValueError, "Incomplete action argument"):
                ask("Gold after my second successful purchase of rope?")

    def test_target_integrity(self):
        with LiveTape(codec="zstd") as tape:
            row = entry(
                "quest",
                1,
                {"gold": 8},
                {"gold": 6},
                {"type": "buy", "item": "rope"},
                "ok",
            )
            row["value"]["action"]["item"] = "torch"
            tape.put(agent="world", **row)
            with self.assertRaisesRegex(ValueError, "Untrusted"):
                resolve(
                    tape,
                    "quest",
                    "world",
                    "buy",
                    1,
                    "gold",
                    "after",
                    argument={"item": "rope"},
                )
            for arg in (
                {},
                {"type": "buy"},
                {"item": "rope", "dest": "cave"},
                {"item": "rope:ok"},
            ):
                with self.assertRaises(ValueError):
                    tape.recall_event(concept="quest:buy", author="world", argument=arg)
