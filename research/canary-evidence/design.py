"""Exact fixed-sample study of promotion on paired inference probes.

Each independent case is a binary mismatch. A cutoff is inclusive: promote
when every monitored count is at most its cutoff. All calculations use
integer binomial masses and rational arithmetic until CSV serialization.
No stopping early, retries, hardware measurements or empirical fit.
"""

import csv
from decimal import Decimal, localcontext
from fractions import Fraction as F
from itertools import product
from math import prod
from pathlib import Path

WEIGHTS = (55, 15, 10, 8, 5, 4, 2, 1)
P0, P1 = F(1, 200), F(1, 20)
ALPHA, BETA = F(1, 20), F(1, 100)


def masses(n, p, c):
    """Integer numerators for P(X=0), ..., P(X=c) and a common denominator."""
    if n < 0 or c < 0 or not 0 <= p <= 1:
        raise ValueError("invalid binomial parameters")
    if isinstance(p, float):
        p = F(str(p))
    a, d = p.numerator, p.denominator
    if a == d:
        return [int(i == n) for i in range(c + 1)], 1
    b = d - a
    terms = [b ** n]
    for i in range(c):
        terms.append(terms[-1] * (n - i) * a // ((i + 1) * b))
    return terms, d ** n


def cdf(n, p, c):
    """P[Binomial(n,p) <= c] for a nonnegative integer cutoff."""
    terms, denominator = masses(n, p, c)
    return F(sum(terms), denominator)


def cutoff(n, p0, alpha):
    """Smallest nonnegative c giving healthy rollback probability <= alpha."""
    for c in range(n + 1):
        if cdf(n, p0, c) >= 1 - alpha:
            return c
    raise ValueError("no valid cutoff")


def minimum_design(cells, p0=P0, p1=P1, alpha=ALPHA, beta=BETA):
    """Minimum equal n for Bonferroni rollback and worst-case promotion limits.

    For a fixed c the CDF decreases with n. Find the first n meeting the
    bad-cell bound by bisection. If it fails the healthy bound, so will
    all larger n for this c. The first feasible c minimizes n because the
    minimum n meeting the bad-cell bound cannot decrease as c grows.
    """
    if cells < 1 or not (0 <= p0 < p1 <= 1 and 0 < alpha < 1 and 0 < beta < 1):
        raise ValueError("invalid study parameters")
    c = 0
    while True:
        low, high = c, c + 1
        while cdf(high, p1, c) > beta:
            high *= 2
        while low + 1 < high:
            mid = (low + high) // 2
            if cdf(mid, p1, c) <= beta:
                high = mid
            else:
                low = mid
        if 1 - cdf(high, p0, c) <= alpha / cells:
            return high, c
        c += 1


def allocate(total, weights=WEIGHTS):
    """Hamilton apportionment, breaking equal remainders by lower index."""
    if total < 0 or not weights or min(weights) < 0 or sum(weights) <= 0:
        raise ValueError("invalid budget or weights")
    units, remainders = zip(*(divmod(total * w, sum(weights)) for w in weights))
    order = sorted(range(len(weights)), key=lambda i: (-remainders[i], i))
    extra = set(order[:total - sum(units)])
    return tuple(q + int(i in extra) for i, q in enumerate(units))


def promotion(quotas, rates, limits):
    """Probability all local gates pass, or the single pooled gate passes."""
    if len(quotas) != len(rates) or len(limits) not in (1, len(quotas)):
        raise ValueError("incompatible cell counts")
    if len(limits) == len(quotas):
        return prod(cdf(n, p, c) for n, p, c in zip(quotas, rates, limits))
    # Discard mass above c at each step. Later counts are nonnegative.
    c = limits[0]
    counts, denominator = [1] + [0] * c, 1
    for n, p in zip(quotas, rates):
        terms, d = masses(n, p, c)
        counts = [sum(counts[j] * terms[k - j] for j in range(k + 1))
                  for k in range(c + 1)]
        denominator *= d
    return F(sum(counts), denominator)


def vector(values):
    return "|".join(map(str, values))


def decimal(value):
    with localcontext() as ctx:
        ctx.prec = 21
        return str(Decimal(value.numerator) / Decimal(value.denominator))


def risks():
    """Vectors follow WEIGHTS order. A single limit denotes a pooled count."""
    yield ("allocation", "gate", "scenario", "total_cases", "quotas",
           "max_mismatches", "promote", "rollback")
    k = len(WEIGHTS)
    n, _ = minimum_design(k)
    total = n * k
    scenarios = {"healthy": [P0] * k}
    for i in range(k):
        scenarios[f"bad_cell_{i}"] = [P1 if j == i else P0 for j in range(k)]
    scenarios["diffuse_1pct"] = [F(1, 100)] * k
    scenarios["rare_others_zero"] = [F(0)] * (k - 1) + [P1]
    for allocation, quotas in (("traffic", allocate(total)), ("uniform", (n,) * k)):
        pooled = (cutoff(total, P0, ALPHA),)
        local = tuple(cutoff(q, P0, ALPHA / k) for q in quotas)
        for gate, limits in (("pooled", pooled), ("per_cell", local)):
            for scenario, rates in scenarios.items():
                passed = promotion(quotas, rates, limits)
                yield (allocation, gate, scenario, total, vector(quotas),
                       vector(limits), decimal(passed), decimal(1 - passed))


def sensitivity():
    """Healthy rollback assumes independent cells. Worst bad sets others to 0."""
    yield ("cells", "p0", "p1", "n_per_cell", "max_mismatches", "total_cases",
           "healthy_rollback", "worst_bad_promote")
    for k, p0, p1 in product((1, 4, 8, 16), (F(1, 1000), P0, F(1, 100)),
                             (F(1, 40), P1, F(1, 10))):
        n, c = minimum_design(k, p0, p1)
        yield (k, decimal(p0), decimal(p1), n, c, k * n,
               decimal(1 - cdf(n, p0, c)**k), decimal(cdf(n, p1, c)))


if __name__ == "__main__":
    output = Path(__file__).resolve().parent / "results"
    output.mkdir(exist_ok=True)
    for name, rows in (("risks", risks()), ("sensitivity", sensitivity())):
        with (output / f"{name}.csv").open("w", newline="", encoding="utf-8") as f:
            csv.writer(f, lineterminator="\n").writerows(rows)
        print(f"Wrote results/{name}.csv")
