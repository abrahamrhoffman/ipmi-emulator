"""Run from the project root with python3 -m unittest discover -s tests."""
import json
import math
import unittest

from sparkqual.gate import _critical, evaluate


POLICY = {"limits_pct": {"ttft_ms": 10, "tpot_ms": 10, "tokens_s": 5},
          "confidence": 0.95, "min_pairs": 6}


def rows(n=6):
    # Drift shared between both variants must cancel within each pair.
    return [
        dict(host=host, round=i, variant=variant, ttft_ms=100 * (1+i),
             tpot_ms=10, tokens_s=100 * (h+1), correct=True)
        for i in range(n)
        for h, host in enumerate(("spark0", "spark1"))
        for variant in ("baseline", "candidate")
    ]


class Qualification(unittest.TestCase):
    def run_gate(self, data, verdict, policy=POLICY, rounds=6):
        result = evaluate(data, policy, rounds)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result["verdict"], verdict, result)
        if verdict != "pass":
            self.assertTrue(result["reasons"])
        return result["metrics"]

    def test_critical_values(self):
        self.assertAlmostEqual(_critical(1, 0.95), math.tan(math.pi * 0.475))
        self.assertAlmostEqual(_critical(5, 0.95), 2.57058183564)
        self.assertAlmostEqual(_critical(30, 0.95), 2.04227245630)

    def test_pair_by_key_not_order(self):
        cells = self.run_gate(rows()[::-1], "pass")
        self.assertEqual(len(cells), 6)
        for cell in cells:
            self.assertEqual(cell["estimate_pct"], 0)
            self.assertEqual(cell["lower_pct"], cell["upper_pct"])

    def test_exact_boundaries_pass(self):
        data = rows()
        for row in data[1::2]:
            row.update(ttft_ms=110 * (row["round"] + 1), tpot_ms=11)
            row["tokens_s"] *= 0.95
        self.run_gate(data, "pass")

    def test_no_averaging_away_a_host_regression(self):
        data = rows()
        for row in data[1::2]:
            row["tokens_s"] = 120 if row["host"] == "spark0" else 180
        cells = self.run_gate(data, "fail")
        self.assertAlmostEqual(cells[2]["estimate_pct"], -20)
        self.assertAlmostEqual(cells[5]["estimate_pct"], 10)

    def test_latency_regression(self):
        data = rows()
        for row in data[1::4]:
            row["ttft_ms"] *= 1.25
        cells = self.run_gate(data, "fail")
        self.assertAlmostEqual(cells[0]["estimate_pct"], 25)

    def test_intervals_and_bonferroni(self):
        # df=2 central t probability has the inverse p*sqrt(2/(1-p**2)).
        data = rows(3)
        for row, log_ratio in zip(data[1::4], [-0.02, 0, 0.02]):
            row["tokens_s"] *= math.exp(log_ratio)
        cells = self.run_gate(data, "inconclusive", dict(POLICY, min_pairs=3), 3)
        p = 1 - 0.05/6
        margin = p * math.sqrt(2/(1-p*p)) * 0.02 / math.sqrt(3)
        self.assertAlmostEqual(cells[2]["upper_pct"], 100 * (1-math.exp(-margin)))
        self.assertAlmostEqual(cells[2]["lower_pct"], 100 * (1-math.exp(margin)))
        self.assertAlmostEqual(cells[2]["estimate_pct"], 0)

    def test_correctness(self):
        data = rows()
        data[3]["correct"] = False
        self.run_gate(data, "fail")
        data[16]["correct"] = False
        self.run_gate(data, "inconclusive")

    def test_insufficient_pairs(self):
        self.run_gate(rows(5), "inconclusive", rounds=5)
        self.assertEqual(self.run_gate(rows(1), "inconclusive", rounds=1), [])
        data = rows(1)
        data[1]["correct"] = False
        self.run_gate(data, "fail", rounds=1)

    def test_missing_duplicate_malformed(self):
        data = rows()
        self.run_gate(data[:-1], "inconclusive")
        self.run_gate(data[:-1] + [data[0]], "inconclusive")
        for change in ({"host": "other"}, {"round": True}, {"round": -1},
                       {"variant": "test"}, {"correct": 1}, {"ttft_ms": 0},
                       {"tpot_ms": -2}, {"tokens_s": False}, {"tokens_s": None},
                       {"ttft_ms": math.inf}, {"tokens_s": math.nan}):
            with self.subTest(change=change):
                self.run_gate([dict(data[0], **change)] + data[1:], "inconclusive")
        del data[0]["correct"]
        self.run_gate(data, "inconclusive")

    def test_invalid_policy(self):
        for change in ({"confidence": 1}, {"confidence": math.nan}, {"min_pairs": 1},
                       {"limits_pct": {}}, {"limits_pct": dict(POLICY["limits_pct"], tokens_s=100)}):
            self.run_gate(rows(), "inconclusive", dict(POLICY, **change))


if __name__ == "__main__":
    unittest.main()
