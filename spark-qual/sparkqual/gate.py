"""A paired noninferiority gate on per-run metrics, separately for each Spark.

Assume independent rounds and approximately normal log ratios within a host.
Requests inside a run are not independent replicates. Use a fixed sample size
and balance the run order to mitigate warmup and thermal drift. Bonferroni
controls the family error across both hosts and all metrics, even when these
metrics are correlated. Repeated peeking invalidates that confidence level.
"""

import math
import statistics

_HOSTS = ("spark0", "spark1")
_METRICS = ("ttft_ms", "tpot_ms", "tokens_s")


def _critical(df, coverage):
    """Positive cutoff containing the central 'coverage' mass of Student's t.

    Substitute t = sqrt(df) * tan(theta). The density is proportional to
    cos(theta)**(df-1), whose integral has a short integer-power recurrence.
    """
    def area(theta):
        s, c = math.sin(theta), math.cos(theta)
        parity = (df - 1) % 2
        value = s if parity else theta
        for power in range(parity + 2, df, 2):
            value = (s * c ** (power - 1) + (power - 1) * value) / power
        return value

    lo, hi = 0.0, math.pi / 2
    if not 0 < coverage < 1:
        raise ValueError("confidence too close to a numerical boundary")
    target = coverage * area(hi)
    for _ in range(56):
        mid = (lo + hi) / 2
        if area(mid) < target:
            lo = mid
        else:
            hi = mid
    return math.sqrt(df) * math.tan(hi)


def _interval(data, host, metric, limit, rounds, cutoff):
    logs = []
    for i in range(rounds):
        ratio = data[host, i, "candidate"][metric] / data[host, i, "baseline"][metric]
        if not math.isfinite(ratio) or ratio <= 0:
            raise ValueError("unrepresentable candidate/baseline ratio")
        logs.append(math.log(ratio))
    mean = statistics.fmean(logs)
    margin = cutoff * statistics.stdev(logs) / math.sqrt(rounds)
    sign = -1 if metric == "tokens_s" else 1

    def regression(x):
        pct = 100 * sign * math.expm1(x)
        if not math.isfinite(pct):
            raise ValueError("unrepresentable confidence interval")
        # Avoid turning a ratio exactly on the limit into a failure by roundoff.
        return limit if math.isclose(pct, limit, rel_tol=1e-14, abs_tol=1e-12) else pct

    return dict(host=host, metric=metric, estimate_pct=regression(mean),
                lower_pct=regression(mean - sign * margin),
                upper_pct=regression(mean + sign * margin), limit_pct=limit)


def _number(x):
    return type(x) in (int, float) and math.isfinite(x)


def validate_policy(policy, rounds):
    limits = policy["limits_pct"]
    if (type(rounds) is not int or rounds < 1 or type(policy["min_pairs"]) is not int
            or policy["min_pairs"] < 2):
        raise ValueError("expected positive rounds and min_pairs of at least two")
    if not _number(policy["confidence"]) or not 0 < policy["confidence"] < 1:
        raise ValueError("confidence must lie strictly between zero and one")
    if (not isinstance(limits, dict) or set(limits) != set(_METRICS)
            or any(not _number(x) or x < 0 for x in limits.values())
            or limits["tokens_s"] >= 100):
        raise ValueError("invalid limits_pct for ttft_ms, tpot_ms or tokens_s")


def _validate(rows, policy, rounds):
    validate_policy(policy, rounds)
    data = {}
    for index, row in enumerate(rows):
        host, i, variant = key = row["host"], row["round"], row["variant"]
        if (host not in _HOSTS or type(i) is not int or not 0 <= i < rounds
                or variant not in ("baseline", "candidate") or type(row["correct"]) is not bool):
            raise ValueError(f"invalid identity or correctness flag in row {index}")
        if key in data:
            raise ValueError(f"duplicate {host} round {i} {variant}")
        for metric in _METRICS:
            if not _number(row[metric]) or row[metric] <= 0:
                raise ValueError(f"invalid {metric} for {host} round {i} {variant}")
        data[key] = row
    expected = 2 * len(_HOSTS) * rounds
    if len(data) != expected:
        raise ValueError(f"incomplete pairs ({len(data)} of {expected} rows)")
    return data


def evaluate(rows, policy, rounds):
    """Return a JSON-safe decision. Only 'pass' permits promotion.

    Each margin is an allowed percent regression. Passing requires every
    upper bound at or below its margin. Any lower bound above its margin is
    evidence of a regression. A noisy or incomplete run cannot qualify.
    """
    metrics, failures, uncertain = [], [], []
    try:
        data = _validate(rows, policy, rounds)
        for (host, i, variant), row in data.items():
            if not row["correct"]:
                message = f"{host} round {i} {variant} correctness check failed"
                if variant == "baseline":
                    return dict(verdict="inconclusive", reasons=[message], metrics=[])
                failures.append(message)
        enough = rounds >= policy["min_pairs"]
        if not enough:
            uncertain.append(f"need {policy['min_pairs']} pairs per host, observed {rounds}")
        if rounds >= 2:
            comparisons = len(_HOSTS) * len(_METRICS)
            cutoff = _critical(rounds - 1, 1 - (1 - policy["confidence"]) / comparisons)
            for host in _HOSTS:
                for metric in _METRICS:
                    limit = policy["limits_pct"][metric]
                    cell = _interval(data, host, metric, limit, rounds, cutoff)
                    metrics.append(cell)
                    if enough and cell["upper_pct"] > limit:
                        if cell["lower_pct"] > limit:
                            failures.append(f"{host} {metric} regression exceeds {limit}%")
                        else:
                            uncertain.append(f"{host} {metric} interval crosses {limit}%")
    except (ArithmeticError, KeyError, TypeError, ValueError) as error:
        return dict(verdict="inconclusive", reasons=[f"Invalid evidence ({error})"], metrics=[])
    verdict = "fail" if failures else "inconclusive" if uncertain else "pass"
    return dict(verdict=verdict, reasons=failures + uncertain, metrics=metrics)
