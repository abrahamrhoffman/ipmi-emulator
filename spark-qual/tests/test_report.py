"""Run with python3 -m unittest discover -s tests -p test_report.py."""

from html.parser import HTMLParser
import unittest

from sparkqual.report import prometheus, render


def sample(mode="demo"):
    data = {
        "run_id": "20261216T010101Z-a01b2c3d", "mode": mode,
        "started_at": "2026-12-16T01:01:01Z", "elapsed_s": 122.6, "feedback_s": 23.7,
        "gpu_hours": 0 if mode == "demo" else 0.5,
        "config": {
            "rounds": 6, "policy": {"confidence": 0.95},
            "workload": {"requests": 32, "concurrency": 2, "max_tokens": 48},
            "baseline": {"image": "vllm/vllm-openai@sha256:" + "a" * 64},
            "candidate": {"image": "vllm/vllm-openai@sha256:" + "b" * 64, "revision": "913cdf"},
            "model": {"repo": "Qwen/Qwen2.5-1.5B-Instruct", "revision": "fa8ae5d"},
        },
        "hosts": {"spark0": {"gpu": "GB10", "driver": "v1"}},
        "gate": {"verdict": "fail", "reasons": ["spark1 tokens_s regression exceeds 5%"],
                 "metrics": []}, "rows": [],
    }
    for host in ("spark0", "spark1"):
        for metric, limit in [("ttft_ms", 10), ("tpot_ms", 10), ("tokens_s", 5)]:
            estimate = 12 if host == "spark1" and metric == "tokens_s" else -3
            data["gate"]["metrics"].append({
                "host": host, "metric": metric, "limit_pct": limit, "estimate_pct": estimate,
                "lower_pct": estimate - 5, "upper_pct": estimate + 5,
            })
        for i in range(6):
            for variant in ("baseline", "candidate"):
                data["rows"].append({
                    "round": i, "host": host, "variant": variant, "ttft_ms": 40,
                    "ttft_p99_ms": 42, "tpot_ms": 12, "tpot_p99_ms": 14,
                    "tokens_s": 97, "correct": True, "checks": [{"passed": True, "actual": "9"}],
                    "gpu_seconds": 0,
                })
    return data


class Tags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)


class ReportTest(unittest.TestCase):
    def test_demo_history_and_measurements(self):
        previous, current = sample(), sample()
        previous["run_id"] = "prior"
        live = dict(previous, run_id="secret", mode="live")
        doc = render(current, [previous, current, live])
        self.assertIn("Simulated", doc)
        self.assertIn("prior", doc)
        self.assertNotIn("secret", doc)
        self.assertIn("12 / 12", doc)
        self.assertIn("6 / 6", doc)
        self.assertIn("+12.00%", doc)
        self.assertIn("+7.00% to +17.00%", doc)
        self.assertIn("913cdf", doc)
        self.assertEqual(Tags(doc).tags.count("details"), 6)
        self.assertNotIn("--live", doc)

    def test_live_and_injection(self):
        run = sample("live")
        payload = '</li><script>alert("x")</script>'
        run["rows"][0]["checks"][0].update({"passed": False, "actual": payload})
        run["gate"]["reasons"] = [payload]
        run["config"]["candidate"]["image"] = payload
        doc = render(run, [])
        self.assertIn("&lt;script&gt;", doc)
        self.assertNotIn("script", Tags(doc).tags)
        self.assertIn("replay " + run["run_id"] + " --live", doc)
        self.assertIn("5 / 6", doc)
        self.assertIn("1 failed check", doc)

    def test_real_measurement_metadata(self):
        run = sample("live")
        run["config"]["baseline"].update(prefix_cache=False)
        run["config"]["candidate"].update(prefix_cache=True)
        run["rows"][0].update(startup_s=32.5, before={"temperature_c": 40},
                              after={"temperature_c": 50}, image_id="sha256:123")
        doc = render(run, [])
        self.assertIn("40.0 °C → 50.0 °C", doc)
        self.assertIn("32.50 s", doc)
        self.assertIn("baseline off → candidate on", doc)
        self.assertIn("sha256:123", doc)

    def test_error_report(self):
        run = {"run_id": "x", "mode": "live", "error": "No GPU", "feedback_s": None}
        doc = render(run, [])
        self.assertIn("ERROR", doc)
        self.assertIn("No GPU", doc)
        self.assertNotIn("None", doc)
        gauges = prometheus(run)
        self.assertNotIn("sparkqual_feedback_seconds{", gauges)
        self.assertIn('sparkqual_gate_verdict{mode="live",verdict="error"} 1', gauges)

    def test_exposition(self):
        gauges = prometheus(sample("live"))
        self.assertIn('sparkqual_gpu_seconds{mode="live"} 1800', gauges)
        self.assertIn('sparkqual_gate_verdict{mode="live",verdict="fail"} 1', gauges)
        self.assertIn('sparkqual_regression_ratio{mode="live",host="spark1",metric="tokens_s"} 0.12', gauges)
        self.assertIn('sparkqual_completed_pairs{mode="live",host="spark0"} 6', gauges)
        self.assertTrue(gauges.endswith("\n"))
        self.assertIn('mode="demo"', prometheus(sample()))
