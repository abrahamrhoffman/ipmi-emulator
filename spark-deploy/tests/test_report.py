"""Smoke tests for both offline snapshot formats."""
import copy
from html.parser import HTMLParser
import unittest

from sparkdeploy.report import prometheus, render


def fixture():
    stamp = "2026-01-02T08:30:21.000123-05:00"
    baseline = dict(prefix_cache=False, max_batch=8, fault_pct=0, percent=0)
    data = dict(requests=100, errors=2, mismatches=0, p95_ms=1.2,
                percent=10, exposed=10, revision="c" * 64)
    return dict(
        run_id="run-123", state="rolled_back", mode="demo",
        reason="The canary returned two errors.", step=0,
        created_at=stamp, updated_at=stamp, manifest_sha="d" * 64, service_sha="e" * 64,
        signer="simulated", candidate=dict(prefix_cache=True, max_batch=16, fault_pct=20),
        policy=dict(max_errors=0, max_p95_ms=100, windows=2),
        stages=[dict(node=name, percent=p) for p in (10, 50, 100) for name in ("spark0", "spark1")],
        nodes={h: dict(revision="a" * 64, config=baseline, sequence=3) for h in ("spark0", "spark1")},
        events=[
            dict(at=stamp, kind="probe", node="spark0", message="Canary", step=0, data=data),
            dict(at=stamp, kind="probe", node="spark0", message="Back to baseline", step=0,
                 data=dict(data, errors=0, revision="a" * 64, p95_ms=1.3, percent=0, exposed=0))
        ]
    )


class Tags(HTMLParser):
    def __init__(self, doc):
        super().__init__()
        self.tags = []
        self.attrs = []
        self.feed(doc)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs.extend(k for k, _ in attrs)


class ReportTest(unittest.TestCase):
    def test_canary_history_is_distinct_from_restored_state(self):
        snapshot = fixture()
        original = copy.deepcopy(snapshot)
        html = render(snapshot)
        for part in ("Simulation", "Rolled back", snapshot["reason"], "0 / 6 gates cleared",
                     "10 / 100", "0 / 100", "13:30:21.000", "Injected faults 20%", "e" * 64):
            self.assertIn(part, html)
        self.assertEqual(html.count("0% candidate"), 2)
        self.assertEqual(html.count('class="alert"'), 1)
        self.assertEqual(Tags(html).tags.count("article"), 2)
        self.assertLess(html.index("Canary"), html.index("Back to baseline"))
        self.assertEqual(snapshot, original)

    def test_partial_and_paused(self):
        s = dict(fixture(), mode="docker", state="paused", events=[], nodes={"spark1": {"config": None}},
                 reason="", step=2)
        html = render(s)
        self.assertIn("Docker test", html)
        self.assertIn("No probe windows", html)
        self.assertIn("2 / 6 gates cleared", html)
        self.assertEqual(html.count("Next gate"), 1)
        self.assertNotIn("0% candidate", html)
        self.assertNotIn("sparkdeploy_cohort_ratio{", prometheus(s))
        s.update(mode="live", state="recovery_required")
        s["nodes"]["spark0"] = {"config": ["unexpected configuration"]}
        self.assertIn("LAN deployment", render(s))
        self.assertIn("Recovery required", render(s))
        self.assertNotIn("sparkdeploy_cohort_ratio{", prometheus(s))

    def test_escaping_mode_whitelist_and_no_remote_resources(self):
        payload = '"><script>payload()</script><a href="https://example.org">'
        s = dict(fixture(), reason=payload, signer=payload, mode=payload, state=payload)
        s["events"][0].update(message=payload, node=payload, kind=payload)
        html = render(s)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("default-src 'none'", html)
        self.assertNotIn("script", Tags(html).tags)
        self.assertNotIn("href", Tags(html).attrs)
        self.assertNotIn("src", Tags(html).attrs)
        metrics = prometheus(s)
        self.assertNotIn("payload", metrics)
        self.assertIn('mode="unknown",state="unknown"', metrics)

    def test_thresholds_and_missing_evidence(self):
        s = fixture()
        d = s["events"][0]["data"]
        d.update(errors=0, mismatches=0, p95_ms=100)
        self.assertNotIn('class="alert"', render(s))
        d.update(mismatches=1, p95_ms=101, exposed=1)
        self.assertIn("Coverage + Routing + Latency", render(s))
        d.pop("requests")
        self.assertIn("Incomplete", render(s))

    def test_metrics_have_bounded_labels_and_seconds(self):
        s = fixture()
        metrics = prometheus(s)
        self.assertIn('sparkdeploy_state{mode="demo",state="rolled_back"} 1\n', metrics)
        self.assertIn('sparkdeploy_cohort_ratio{mode="demo",node="spark0"} 0\n', metrics)
        self.assertIn('sparkdeploy_probe_p95_seconds{mode="demo",node="spark0"} 0.0013\n', metrics)
        self.assertIn('sparkdeploy_run_errors{mode="demo"} 2\n', metrics)
        self.assertIn('sparkdeploy_probe_errors{mode="demo",node="spark0"} 0\n', metrics)
        self.assertEqual(metrics.count("sparkdeploy_probe_errors{"), 1)
        self.assertNotIn(s["run_id"], metrics)
        self.assertNotIn(s["manifest_sha"], metrics)
        self.assertTrue(metrics.endswith("\n"))
