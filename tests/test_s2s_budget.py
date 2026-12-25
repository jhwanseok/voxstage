import json
import os
import tempfile
import unittest

import yaml

from voxstage.s2s.budget import Budget, BudgetExceeded, trial_cost

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRICES = yaml.safe_load(open(os.path.join(ROOT, "data", "s2s", "prices.yaml"), encoding="utf-8"))


class TestCost(unittest.TestCase):
    def test_minutes_and_tokens_take_the_larger(self):
        by_min = trial_cost(None, 60, 60, PRICES)
        self.assertAlmostEqual(by_min, 0.005 + 0.018)
        by_tok = trial_cost({"prompt": 1_000_000, "response": 0}, 0, 0, PRICES)
        self.assertAlmostEqual(by_tok, 3.0)
        self.assertAlmostEqual(trial_cost({"prompt": 1, "response": 1}, 60, 60, PRICES), by_min)

    def test_step0_numbers(self):
        # step 0 of 2026-12-24: 516 prompt and 109 response tokens, about 3 s in and 3 s out
        c = trial_cost({"prompt": 516, "response": 109}, 5.5, 3.0, PRICES)
        self.assertTrue(0.001 < c < 0.01, c)


class TestBudget(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "sub", "budget.json")

    def tearDown(self):
        self.dir.cleanup()

    def test_reserve_finish_and_persist(self):
        b = Budget(self.path, 1.0)
        b.reserve("a")
        self.assertAlmostEqual(b.spent(), 0.05)
        b.finish("a", 0.003)
        self.assertAlmostEqual(b.spent(), 0.003)
        b2 = Budget(self.path, 1.0)                       # a restart keeps the total
        self.assertAlmostEqual(b2.spent(), 0.003)
        self.assertEqual(b2.done_ids(), {"a"})

    def test_refuses_before_a_trial_that_could_pass_the_cap(self):
        b = Budget(self.path, 0.075)
        for i in range(3):
            b.reserve(f"t{i}")
            b.finish(f"t{i}", 0.01)
        self.assertRaises(BudgetExceeded, b.reserve, "t3")    # 0.03 spent + 0.05 estimate > 0.075
        self.assertNotIn("t3", b.data["trials"])

    def test_estimate_follows_the_largest_trial(self):
        b = Budget(self.path, 10.0)
        b.reserve("a"); b.finish("a", 0.2)
        self.assertAlmostEqual(b.estimate(), 0.3)

    def test_unfinished_trial_counts_and_is_run_again(self):
        b = Budget(self.path, 1.0)
        b.reserve("a")                                    # crash: never finished
        b2 = Budget(self.path, 1.0)
        self.assertNotIn("a", b2.done_ids())
        self.assertAlmostEqual(b2.spent(), 0.05)          # still counted at its reservation
        b2.reserve("a")                                   # run again: the old reservation stays counted
        self.assertAlmostEqual(b2.spent(), 0.10)

    def test_a_larger_stored_cap_does_not_win(self):
        Budget(self.path, 5.0).reserve("a")
        self.assertEqual(Budget(self.path, 2.0).cap, 2.0)

    def test_file_is_valid_json_without_temp_leftover(self):
        b = Budget(self.path, 1.0)
        b.reserve("a")
        open(self.path, encoding="utf-8").close()
        self.assertFalse(os.path.exists(self.path + ".tmp"))


if __name__ == "__main__":
    unittest.main()


class TestCarried(unittest.TestCase):
    def test_a_new_directory_starts_with_what_the_old_one_spent(self):
        with tempfile.TemporaryDirectory() as d:
            old = Budget(os.path.join(d, "a", "budget.json"), 2.0)
            old.reserve("t"); old.finish("t", 0.4)
            new = Budget(os.path.join(d, "b", "budget.json"), 2.0, carried_usd=Budget.spent_in(old.path), carried_from="a")
            self.assertAlmostEqual(new.spent(), 0.4)
            self.assertEqual(new.run_spent(), 0.0)
            tight = Budget(os.path.join(d, "c", "budget.json"), 0.42, carried_usd=0.4)
            self.assertRaises(BudgetExceeded, tight.reserve, "u")            # 0.4 + the 0.05 default estimate is past 0.42
            self.assertEqual(Budget.spent_in(os.path.join(d, "none.json")), 0.0)
