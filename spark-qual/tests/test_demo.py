"""Exercise the qualification gate with simulated two-Spark samples."""

import json
import unittest

from sparkqual.demo import simulate
from sparkqual.gate import evaluate


CONFIG = {
    "workload": {"model": "demo", "max_tokens": 8, "prompts": ["a", "b"],
                 "checks": [{"prompt": "two plus two", "expected": "4"}],
                 "requests": 5, "concurrency": 2, "warmup": 1, "timeout_s": 3, "seed": 9},
    "policy": {"limits_pct": {"ttft_ms": 10, "tpot_ms": 10, "tokens_s": 5},
               "confidence": 0.95, "min_pairs": 6},
}


def decision(scenario):
    runs = [
        dict(simulate(host, i, variant, CONFIG, scenario), host=host, round=i, variant=variant)
        for i in range(6) for host in ("spark0", "spark1") for variant in ("baseline", "candidate")
    ]
    return evaluate(runs, CONFIG["policy"], 6)


class DemoTest(unittest.TestCase):
    def test_scenarios(self):
        for scenario, verdict in (("healthy", "pass"), ("noisy", "inconclusive"),
                                  ("wrong-answer", "fail"), ("regression", "fail")):
            with self.subTest(scenario=scenario):
                actual = decision(scenario)
                self.assertEqual(actual["verdict"], verdict, actual)
                if scenario == "regression":
                    self.assertEqual(len(actual["reasons"]), 1)
                    self.assertIn("spark1 tokens_s", actual["reasons"][0])
                    cell = next(c for c in actual["metrics"]
                                if c["metric"] == "tokens_s" and c["host"] == "spark1")
                    self.assertAlmostEqual(cell["estimate_pct"], 15)

    def test_simulation_envelope(self):
        row = simulate("spark0", 2, "candidate", CONFIG, "wrong-answer")
        self.assertEqual(row, simulate("spark0", 2, "candidate", CONFIG, "wrong-answer"))
        json.dumps(row, allow_nan=False)
        self.assertFalse({"host", "round", "variant", "gate"} & row.keys())
        self.assertTrue(row["simulated"])
        self.assertEqual(row["gpu_seconds"], 0)
        self.assertFalse(row["correct"])
        self.assertNotEqual(row["checks"][0]["actual"], "4")
        self.assertEqual(row["output_tokens"], 40)
        self.assertAlmostEqual(row["tokens_s"], 40 / row["duration_s"])
        self.assertEqual([s["prompt_index"] for s in row["samples"]], [0, 1, 0, 1, 0])
        self.assertEqual(row["ttft_p99_ms"], max(s["ttft_ms"] for s in row["samples"]))

    def test_unknown_scenario_rejected(self):
        with self.assertRaises(ValueError):
            simulate("spark0", 0, "baseline", CONFIG, "invalid")


if __name__ == "__main__":
    unittest.main()
