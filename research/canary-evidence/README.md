# Canary evidence for inference rollouts

**Eight predictions changed. The positive rate stayed exactly the same.** A pooled comparison of paired predictions also passed. Checking the affected configuration separately stopped the rollout.

[Run the experiment](#run-it) · [Derivation and limits](METHODS.md) · [CPU example](PROBE.md) · [Research program](PROGRAM.md) · [Machine-readable results](results/)

This is an offline study of how much evidence should justify advancing an inference release. It extends the question behind [SparkDeploy](../../spark-deploy/README.md). Once routing, health checks and recovery work, can we detect a change in behavior that affects only one serving path?

## One counterexample

A four-feature classifier on a CPU uses two different orders of floating-point addition. The candidate switches order on one of eight synthetic execution paths. Four labels flip in each direction. Every reference score is checked against a higher-precision sum.

| Trial | Paired differences | Largest cell count | Pooled check | Per-cell check |
|---|---:|---:|---|---|
| Unchanged control | 0 / 1,832 | 0 / 229 | Promote | Promote |
| Candidate | 8 / 1,832 | 8 / 229 | Promote | Roll back |

The pooled rule allows 14 differences overall. The local rule allows four in each cell. The [inputs are deliberately constructed](PROBE.md) to explain why the decisions differ. These observed counts describe the fixture only. All decisions are advisory. No live services change.

## What happens under different fault patterns?

![At the same cost, the rare fault passes 91.90% of the time with traffic allocation and pooling, and 0.93% with equal allocation and local checks. For diffuse faults those rates reverse direction to 18.65% and 50.62%.](results/risks.svg)

These are **exact probabilities under a model** of independent binary disagreements. They are separate from the CPU demonstration. One cell represents 1% of traffic. A fault in that cell raises disagreement from 0.5% to 5%. Equal allocation buys coverage, while per-cell limits prevent dilution. A common-path fault favors traffic allocation. When every cell shifts to 1%, pooling is more sensitive.

**The cost of covering both cases.** Simply requiring both checks at 1,832 cases rejects 8.06% of healthy releases, above the 5% target. A joint search over equal quotas and integer thresholds finds a minimum of **2,584 cases**, 41% more, for the three illustrative limits below.

| Assumed behavior | Risk limit | Combined rule | Same rule with paired dependence¹ |
|---|---:|---:|---:|
| Roll back a healthy release | ≤5% | 4.69% | 15.25% |
| Promote with one cell at 5% and others perfect | ≤1% | 0.31% | 3.62% |
| Promote with all cells at 1% | ≤10% | 9.79% | 15.59% |

¹ In the stress model, adjacent rows share one outcome in independent blocks of two within each cell. The last row is independent. This is a sensitivity test. **Distinct IDs alone cannot establish independent evidence.** [Search space, assumptions and full tables](METHODS.md)

## Run it

From the repository root on Linux with Make, Python 3.10+ and a C++17 compiler. The programs use the standard libraries. No network access, weights, containers, keys or accelerators are needed.

```sh
cd research/canary-evidence
make demo
make check
make tables
```

`demo` builds the binaries, runs both policies on separate fixtures and checks each expected decision. `check` recomputes the statistical tables, exercises invalid evidence and compares the compiled replay with [the saved record](results/replay.json). `tables` regenerates the four CSVs and the chart.

For a single replay, run each command separately. The last returns **1** for the intended veto.

```sh
./probe control combined > roster.csv
./probe candidate combined > candidate.csv
./gate combined toy 1 roster.csv < candidate.csv
```

**Why a roster matters.** A missing case can be replaced by a different one without changing the counts. The initial implementation accepted that substitution. The gate now checks each session, cell and expected label against a separate control panel. [Regression tests](test_gate.py) also swap two cells while preserving both quotas. Neither check can establish independence.

## Decision and next test

Keep this as a shadow check. A configuration-specific veto can protect a rare path at substantial cost. Before any enforcement, measure the number of independent units, the time to fill the rarest cell, false alarms on unchanged runs and the operational harm of delaying a release. The [next experiments](PROGRAM.md) define when to abandon this design.

**Provenance.** This independent project uses public references and synthetic data. An AI coding assistant generated the initial design, implementation, tests and documentation and ran the CPU checks. No employer data, internal deployment architecture or measurements from a production model are represented.
