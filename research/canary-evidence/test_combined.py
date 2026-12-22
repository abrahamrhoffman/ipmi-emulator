"""Small exact oracles and a check against the published search."""
import csv
from itertools import product
from pathlib import Path
import unittest

from combined import (F, P0, P1, BETA, ALPHA, DIFFUSE, TARGET, block_law,
                      cdf, clustered, joint, search, study)


class CombinedTests(unittest.TestCase):
    def test_exhaustive_toy_joint(self):
        for cap, total in product(range(4), range(7)):
            count = sum(max(sum(x[:3]), sum(x[3:])) <= cap and sum(x) <= total
                        for x in product(range(2), repeat=6))
            self.assertEqual(joint(3, F(1, 2), cap, total, 2), F(count, 64))

    def test_blocks_with_remainder(self):
        # Blocks of 3, 3 and 1. Valid counts 0,1,3,4,6,7.
        weights, d = block_law(7, F(1, 2), 7, 3)
        self.assertEqual((weights, d), ([1, 1, 0, 2, 2, 0, 1, 1], 8))
        self.assertEqual(joint(7, F(1, 2), 4, 4, 1, 3), F(6, 8))

    def test_binding_constraints(self):
        self.assertGreater(1-joint(229, P0, 4, 14), ALPHA)
        self.assertGreater(joint(322, DIFFUSE, 6, 19), TARGET)
        self.assertLessEqual(1-joint(323, P0, 6, 19), ALPHA)
        self.assertLessEqual(cdf(323, P1, 6), BETA)
        self.assertLessEqual(joint(323, DIFFUSE, 6, 19), TARGET)
        self.assertGreater(1-joint(323, P0, 6, 19, block=2), ALPHA)

    def test_small_bound(self):
        with self.assertRaises(ValueError):
            search(bound=5)

    def test_published_policy_and_tables(self):
        for name, rows in (("combined", study()), ("clustered", clustered())):
            data = [["" if x is None else str(x) for x in row] for row in rows]
            if name == "combined":
                self.assertEqual(data[-1][0:4], ["optimized", "2584", "6", "19"])
            with (Path(__file__).parent / "results" / f"{name}.csv").open() as src:
                self.assertEqual(list(csv.reader(src)), data)
