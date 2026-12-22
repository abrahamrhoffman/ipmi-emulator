"""Independent checks on calibration, convolution and the published tables."""

import csv
import unittest
from fractions import Fraction as F
from itertools import product
from math import comb, prod
from pathlib import Path

import design as d


def reference(n, p, c):
    """Direct binomial expansion, independent of the PMF recurrence."""
    return sum(comb(n, j) * p**j * (1 - p)**(n - j)
               for j in range(min(c, n) + 1))


class DesignTests(unittest.TestCase):
    def test_binomial_and_boundaries(self):
        for p, n in product((F(0), F(1, 3), F(1)), range(6)):
            for c in range(n + 3):
                self.assertEqual(d.cdf(n, p, c), reference(n, p, c))
        self.assertEqual(d.cdf(229, .005, 4), reference(229, F(1, 200), 4))

    def test_minimality_by_exhaustive_sample_sizes(self):
        for n in range(1, 230):
            # Larger cutoffs only increase promotion. This is the first
            # cutoff passing the healthy bound for this sample size.
            c = next(i for i in range(n + 1)
                     if 1 - reference(n, F(1, 200), i) <= F(1, 160))
            if reference(n, F(1, 20), c) <= F(1, 100):
                break
        else:
            self.fail("no feasible sample size found")
        self.assertEqual((n, c), (229, 4))
        self.assertEqual(d.minimum_design(8), (n, c))

    def test_apportionment(self):
        self.assertEqual(d.allocate(1832), (1008, 275, 183, 146, 92, 73, 37, 18))
        self.assertEqual(d.allocate(2, (1, 1, 1)), (1, 1, 0))

    def test_exact_joint_probabilities(self):
        # Enumerate all 16 outcomes for unequal quotas, rates and cutoffs.
        a, b = F(1, 3), F(2, 5)
        pooled = local = F(0)
        for bits in product((0, 1), repeat=4):
            prob = prod(p if flag else 1 - p for p, flag in zip((a, b, b, b), bits))
            if sum(bits) <= 1:
                pooled += prob
            if bits[0] == 0 and sum(bits[1:]) <= 1:
                local += prob
        self.assertEqual(d.promotion((1, 3), (a, b), (1,)), pooled)
        self.assertEqual(d.promotion((1, 3), (a, b), (0, 1)), local)

    def test_limits_and_family_control(self):
        for quotas in (d.allocate(1832), (229,) * 8):
            for sizes in (quotas, (sum(quotas),)):
                alpha = F(1, 20 * len(sizes))
                limits = [d.cutoff(n, d.P0, alpha) for n in sizes]
                for n, c in zip(sizes, limits):
                    self.assertLessEqual(1 - reference(n, d.P0, c), alpha)
                    self.assertGreater(1 - reference(n, d.P0, c - 1), alpha)
                self.assertLessEqual(1 - d.promotion(quotas, (d.P0,) * 8, limits), d.ALPHA)

    def test_cell_location_and_diffuse_tradeoff(self):
        risks = {(a, g, s): F(p) for a, g, s, _, _, _, p, _ in list(d.risks())[1:]}
        self.assertEqual(len(risks), 44)
        for cell in range(8):
            self.assertLess(risks["uniform", "per_cell", f"bad_cell_{cell}"], d.BETA)
        self.assertLess(risks["uniform", "per_cell", "rare_others_zero"], d.BETA)
        self.assertGreater(risks["traffic", "pooled", "bad_cell_7"], F(9, 10))
        self.assertLess(risks["uniform", "pooled", "diffuse_1pct"],
                        risks["uniform", "per_cell", "diffuse_1pct"])

    def test_tables_are_current(self):
        for name, rows in (("risks", d.risks()), ("sensitivity", d.sensitivity())):
            path = Path(d.__file__).parent / "results" / f"{name}.csv"
            with path.open(encoding="utf-8", newline="") as f:
                self.assertEqual(list(csv.reader(f)), [list(map(str, row)) for row in rows])

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            d.minimum_design(8, d.P1, d.P0)
        with self.assertRaises(ValueError):
            d.promotion((1, 2), (d.P0,), (0,))
        with self.assertRaises(ValueError):
            d.allocate(2, (0, 0))


if __name__ == "__main__":
    unittest.main()
