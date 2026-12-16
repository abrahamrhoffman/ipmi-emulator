"""Deterministic fixtures for the full qualification path. No hardware is used."""

import math
import statistics


def simulate(host: str, round_index: int, variant: str, config: dict, scenario: str) -> dict:
    """Build one synthetic run with the same fields as a live benchmark."""
    if host not in ("spark0", "spark1") or variant not in ("baseline", "candidate"):
        raise ValueError("unknown host or variant")
    if scenario not in ("healthy", "regression", "wrong-answer", "noisy"):
        raise ValueError("unknown demo scenario")
    w = config["workload"]
    n, tokens = w["requests"], w["max_tokens"]
    candidate = variant == "candidate"
    wrong = candidate and scenario == "wrong-answer"
    checks = []
    for i, case in enumerate(w["checks"]):
        expected = case["expected"].strip()
        actual = "mismatch " + expected if wrong and i == 0 else expected
        checks.append({"index": i, "expected": expected, "actual": actual,
                       "finish_reason": "stop", "passed": actual == expected})

    # Paired runs share host and round effects. A tiny variation in the
    # candidate keeps the healthy scenario's confidence intervals nonzero.
    phase = round_index + (host == "spark1")
    common = (1.04 if host == "spark1" else 1) * (1 + 0.02 * math.sin(phase))
    change = 1.0
    if candidate:
        change = 1 + 0.003 * math.cos(phase)
        if scenario == "noisy":
            change = math.exp(0.22 if phase % 2 else -0.22)
    stalled = candidate and host == "spark1" and scenario == "regression"
    if stalled:
        change = 1.0  # Only scheduling stalls, not per-request latency.

    samples = []
    lanes = [0.0] * min(n, w["concurrency"])
    for i in range(n):
        jitter = 1 + 0.06 * math.sin(i + phase + w.get("seed", 0))
        ttft = 45 * common * change * jitter
        tpot = 12 * common * change * jitter
        elapsed = ttft + (tokens - 1) * tpot + 0.5
        lanes[i % len(lanes)] += elapsed
        samples.append({"index": i, "prompt_index": i % len(w["prompts"]),
                        "completion_tokens": tokens, "ttft_ms": ttft,
                        "tpot_ms": tpot, "elapsed_ms": elapsed})
    # Synthetic idle time reduces only Spark 1 candidate throughput by 15%.
    duration = max(lanes) / 1000 / (0.85 if stalled else 1)
    result = {
        "simulated": True, "gpu_seconds": 0.0,
        "checks": checks, "correct": bool(checks) and all(c["passed"] for c in checks),
        "duration_s": duration, "output_tokens": n * tokens, "tokens_s": n * tokens / duration,
        "samples": samples,
    }
    for metric in ("ttft", "tpot"):
        values = sorted(s[metric + "_ms"] for s in samples)
        result[metric + "_ms"] = statistics.median(values)
        result[metric + "_p99_ms"] = values[math.ceil(0.99 * n) - 1]
    return result
