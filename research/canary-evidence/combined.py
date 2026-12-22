"""Exact search for a uniform single-look design that detects two fault shapes."""
import csv
from itertools import accumulate
from pathlib import Path

from design import ALPHA, BETA, F, P0, P1, cdf, cutoff, decimal, masses, minimum_design

K = 8
DIFFUSE = F(1, 100)
TARGET = F(1, 10)


def block_law(n, p, local, block):
    """Integer law when a final short block, if any, has its own Bernoulli draw."""
    whole, tail = divmod(n, block)
    terms, d = masses(whole, p, local // block)
    entries = [0] * (local + 1)
    for hits, num in enumerate(terms):
        i = hits * block
        if tail:
            entries[i] += num * (p.denominator - p.numerator)
            if i + tail <= local:
                entries[i + tail] += num * p.numerator
        else:
            entries[i] = num
    return entries, d * (p.denominator if tail else 1)


def sum_law(n, p, local, cells=K, block=1):
    """Unnormalized law of the total on the event that all local checks pass."""
    terms, denominator = block_law(n, p, local, block)
    poly = [1]
    for _ in range(cells):
        nxt = [0] * (len(poly) + local)
        for i, x in enumerate(poly):
            for j, y in enumerate(terms):
                nxt[i+j] += x*y
        poly = nxt
    return list(accumulate(poly)), denominator ** cells


def joint(n, p, local, pooled, cells=K, block=1):
    sums, d = sum_law(n, p, local, cells, block)
    return F(sums[min(pooled, len(sums)-1)], d)


def search(bound=512):
    """Search n, then local cutoff, then total cutoff. No alpha split here."""
    for n in range(1, bound+1):
        # A single bad cell and seven perfect peers imply min(local,total)
        # must meet the single-cell bound. Canonicalize to local <= total.
        for local in range(n+1):
            if cdf(n, P1, local) > BETA:
                break
            if cdf(n, P0, local)**K < 1-ALPHA:
                continue
            sums, d = sum_law(n, P0, local)
            # For this (n,local), the first healthy-feasible pooled limit
            # minimizes promotion at every fault rate.
            pooled = next(i for i, num in enumerate(sums) if num >= (1-ALPHA)*d)
            if joint(n, DIFFUSE, local, pooled) <= TARGET:
                return n, local, pooled
    raise ValueError("no design within search bound")


def study():
    yield ("method", "cases", "local_max", "total_max", "healthy_rollback",
           "worst_single_promote", "diffuse_promote")
    base, c = minimum_design(K)
    n, local, pooled = search()
    for q, v in ((base, c), (n, local)):
        g = cutoff(q*K, P0, ALPHA)
        for label, cell, total in (("pooled", None, g), ("local", v, None),
                                   ("unadjusted_both", v, g), ("optimized", local, pooled)):
            if (label == "optimized" and q != n) or (label == "unadjusted_both" and q == n):
                continue
            def passed(p):
                if cell is None:
                    return cdf(q*K, p, total)
                if total is None:
                    return cdf(q, p, cell)**K
                return joint(q, p, cell, total)
            bad = cdf(q, P1, min(x for x in (cell, total) if x is not None))
            yield (label, q*K, cell, total, decimal(1-passed(P0)),
                   decimal(bad), decimal(passed(DIFFUSE)))


def clustered():
    yield ("policy", "rows_per_cell", "block_size", "independent_units_per_cell",
           "healthy_rollback", "worst_single_promote", "diffuse_promote")
    for policy, n, local, pooled in (("local", 229, 4, 32), ("combined", 323, 6, 19)):
        for block in (1, 2, 4, 8, 16, 32, 64, 128, n):
            terms, d = block_law(n, P1, local, block)
            yield (policy, n, block, (n+block-1)//block,
                   decimal(1-joint(n, P0, local, pooled, block=block)),
                   decimal(F(sum(terms), d)),
                   decimal(joint(n, DIFFUSE, local, pooled, block=block)))


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "results"
    out.mkdir(exist_ok=True)
    for name, rows in (("combined", study()), ("clustered", clustered())):
        with (out / f"{name}.csv").open("w", newline="", encoding="ascii") as f:
            csv.writer(f, lineterminator="\n").writerows(rows)
        print(f"Wrote results/{name}.csv")
