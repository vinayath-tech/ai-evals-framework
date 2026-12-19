"""Tests for tests/eval/passk.py (HW6 Part B). No API calls."""
import unittest
from math import comb

from tests.eval.passk import case_passes, pass_at_k, pass_hat_k


class TestPassAtK(unittest.TestCase):
    def test_hw6_pass_at_k_values(self):
        # All passed, none passed, and k = 1 equals the observed rate.
        self.assertEqual(pass_at_k(5, 5, 3), 1.0)
        self.assertEqual(pass_at_k(5, 0, 3), 0.0)
        self.assertAlmostEqual(pass_at_k(5, 2, 1), 0.4)
        # 2 of 5 passed, pick 3: fails only if all 3 picks are among the 3 failures.
        self.assertAlmostEqual(pass_at_k(5, 2, 3), 1 - 1 / comb(5, 3))
        # Fewer failures than k: some pick must be a pass.
        self.assertEqual(pass_at_k(5, 3, 3), 1.0)

    def test_hw6_pass_hat_k_values(self):
        self.assertEqual(pass_hat_k(5, 5, 5), 1.0)
        self.assertEqual(pass_hat_k(5, 4, 5), 0.0)
        self.assertAlmostEqual(pass_hat_k(5, 4, 1), 0.8)
        self.assertAlmostEqual(pass_hat_k(10, 8, 3), comb(8, 3) / comb(10, 3))

    def test_pass_hat_never_above_pass_at(self):
        for c in range(0, 6):
            for k in range(1, 6):
                # Small tolerance: at k = 1 both equal c/n, up to float rounding.
                self.assertLessEqual(pass_hat_k(5, c, k), pass_at_k(5, c, k) + 1e-12)

    def test_bad_counts_raise(self):
        with self.assertRaises(ValueError):
            pass_at_k(5, 6, 1)
        with self.assertRaises(ValueError):
            pass_at_k(5, 2, 6)
        with self.assertRaises(ValueError):
            pass_hat_k(0, 0, 1)


class TestCasePasses(unittest.TestCase):
    def test_hw6_case_regression_blocks_on_any_failure(self):
        self.assertEqual(case_passes("regression", 5, 5)["decision"], "pass")
        self.assertEqual(case_passes("regression", 4, 5)["decision"], "block")

    def test_capability_never_blocks(self):
        for passes in range(0, 6):
            decision = case_passes("capability", passes, 5, 0.4)
            self.assertEqual(decision["decision"], "report")

    def test_unknown_kind_raises(self):
        with self.assertRaises(ValueError):
            case_passes("unclassified", 5, 5)


if __name__ == "__main__":
    unittest.main()
