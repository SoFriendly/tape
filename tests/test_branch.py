from unittest import TestCase

from benchmarks.branch_plans import PLANS, choose, roll
from tape.branch import Branch, Forecast
from tape.campaign import Campaign
from tape.play import START, play


class BranchTests(TestCase):
    def setUp(self):
        self.game = Campaign()
        self.game.record(START, [])
        play(self.game, "Look around", "look")
        play(self.game, "Swear", "promise")
        self.root = Branch(self.game, 1)

    def test_fork_hides_actual_future_and_isolates_siblings(self):
        with self.assertRaises(IndexError):
            self.root.recall(2)
        a, b = self.root.fork(), self.root.fork()
        play(a, "Decline", "decline")
        play(b, "Drink", "drink")
        c = b.fork()
        play(b, "Get key", "take key")
        play(c, "Walk", "go well")
        self.assertEqual(self.game.recall(2)[0]["oath"], "promise")
        self.assertEqual(a.recall(2)[0]["oath"], "decline")
        self.assertIsNone(c.recall(2)[0]["oath"])
        self.assertEqual(c.recall(2), b.recall(2))
        self.assertNotIn("key", c.recall(3)[0]["inventory"])
        self.assertEqual(b.recall(3)[0]["inventory"]["key"], 1)
        c.recall(2)[0].clear()
        self.assertEqual(b.recall(2)[0]["player"]["hp"], 10)
        self.assertEqual(len(self.root), 2)

    def test_input_and_past_are_isolated(self):
        state, events = self.root.recall(0)
        state["player"]["gold"] = 100
        self.assertEqual(self.game.recall(0)[0], START)
        self.root.record(state, events)
        state.clear()
        self.assertEqual(self.root.recall(2)[0]["player"]["gold"], 100)
        for t in (-1, 3, True):
            with self.assertRaises(IndexError):
                self.root.recall(t)
            with self.assertRaises(IndexError):
                Branch(self.game, t)

    def test_constraint_check_handles_ambiguity_and_no_solution(self):
        bad, good = (roll(self.root, plan) for plan in PLANS[:2])
        self.assertIsNone(choose("a", {"a": bad}))
        self.assertEqual(choose("a", {"a": bad, "b": good}), "b")
        self.assertIsNone(choose("a", {"b": good, "c": good}))
        self.assertIsNone(choose("a", {"a": bad + good}))


class ForecastTests(TestCase):
    def setUp(self):
        self.source = Campaign()
        self.source.record(START, [])
        self.forecast = Forecast(self.source, 0, lambda b, a: play(b, a, a))

    def test_shared_paths_preserve_output_order_and_isolation(self):
        plans = [
            ("drink", "take key"),
            ("drink",),
            (),
            ("drink", "go well"),
            ("drink",),
        ]
        leaves = self.forecast.predict(plans)
        self.assertEqual(self.forecast.simulations, 3)
        self.assertEqual(list(map(len, leaves)), [3, 2, 1, 3, 2])
        play(leaves[1], "look", "look")
        self.assertEqual(len(leaves[4]), 2)
        self.assertEqual(len(self.source.rows), 1)
        with self.assertRaises(IndexError):
            self.forecast.advance("drink")
        self.assertEqual(self.forecast.turn, 0)
        play(self.source, "drink", "drink")
        self.assertTrue(self.forecast.advance("drink"))
        self.assertEqual(
            self.forecast.predict([("take key",)])[0].recall(2), leaves[0].recall(2)
        )
        self.assertEqual(self.forecast.simulations, 3)
        self.assertEqual(len(self.source.rows), 2)

    def test_different_event_same_state_invalidates_history_based_prediction(self):
        def step(branch, action):
            if action == "repeat":
                action = branch.recall(1)[1][0]["player"]
            play(branch, action, action)

        tree = Forecast(self.source, 0, step)
        old = tree.predict([("look", "repeat")])[0]
        play(self.source, "drink", "look")
        self.assertEqual(old.recall(1)[0], self.source.recall(1)[0])
        self.assertFalse(tree.advance("look"))
        new = tree.predict([("repeat",)])[0]
        self.assertEqual(old.recall(2)[0]["player"]["hp"], 6)
        self.assertEqual(new.recall(2)[0]["player"]["hp"], 10)
        self.assertEqual(tree.simulations, 3)

    def test_malformed_steps(self):
        with self.assertRaises(TypeError):
            self.forecast.predict(["drink"])
        with self.assertRaises(TypeError):
            self.forecast.predict([(True,)])
        for count in (0, 2):

            def bad(branch, action, n=count):
                for _ in range(n):
                    play(branch, action, action)

            with self.assertRaises(ValueError):
                Forecast(self.source, 0, bad).predict([("look",)])
        self.assertEqual(len(self.source.rows), 1)
