# A research program for inference release decisions

**Objective.** Determine when an automated rollout can make a defensible decision about behavior across heterogeneous serving paths. The unit of success is an independently reproduced decision and its cost. This is a research plan. Only study 1 has run.

| Study | Key question | Evidence to publish | Decision |
|---|---|---|---|
| 1 · complete | Which fault shapes escape at the same case budget? | [Replays](results/replay.json), [risk tables](results/risks.csv), [exact search](results/combined.csv), [failure model](results/clustered.csv) | Keep enforcement off. Correlation breaks the calibration. |
| 2 · weeks 1–2 | Does the decision follow the build when hosts swap? | Versioned protocol, anonymous paired counts, host and ordering effects, timestamps and failed runs | Stop if host identity explains the result or the reference is unstable. |
| 3 · weeks 3–4 | Can a release collect enough independent evidence within a time and compute budget? | Comparison against pooled, equal local, combined and cost-weighted rules under burst and dependency scenarios | Prefer the simplest rule meeting predeclared error and time limits. |
| 4 · weeks 5–6 | Can a second operator make the same decision after a crash? | Blind replay, disagreement log, overhead, decision record and a second workload | Retain shadow mode until measurement and operations agree. |

## Study 2 · crossover on two independent hosts

Use two isolated replicas on two DGX Spark hosts. Never treat shards of one model as independent controls. Start with a small, redistributable frozen model and deterministic prompts with mechanically scored answers. Record an immutable model revision, tokenizer, container identity, driver and runtime family, decoding settings, batch shape, context length, warm-up procedure, memory pressure and seed. Confirm machine health and job status before any experiment. Keep host identifiers, output text and credentials private.

1. Freeze the protocol in a dated commit before seeing test outcomes. Define eight supported combinations of two runtime paths, two batch classes and two context classes. If a path is unavailable, redesign and recalibrate before collecting data. Use a disjoint pilot to estimate background disagreement, per-cell cost and block length.
2. Define the observable. First compare identical builds (A/A) under both placements. For model quality, classify an adverse pair only when the reference passes a frozen task invariant and the candidate fails it. Track improvements, shared failures and unscorable cases separately. A raw label change alone becomes a diagnostic. An unstable reference or missing evidence yields HOLD.
3. Compare A on host 0 with B on host 1, then reverse assignments using randomized AB/BA order within time blocks. Keep input pairs matched, flush caches symmetrically and balance order. Freeze the independent unit at the largest relevant dependency boundary. Repeated prompts and host swaps supply diagnostics and must not double the sample size.
4. Before promotion analysis, publish per-host A/A, A/B and B/A counts with the paired directions, cost per usable case and missingness. Report the effect of placement and run order. If a mismatch follows the host, isolate that path and investigate. A signal that travels with B under both placements supports further investigation of B.
5. Reserve a second disjoint evaluation panel. The first run is exploratory. Calibrate a separate confirmatory rule for real A/A noise and observed dependencies. If independent support is inadequate, publish the deficit. No live deployment depends on this trial.

## Study 3 · time, cost and correlation

A rare path can take longer to fill than the entire rollout budget. At 1% share and ten eligible independent cases per second overall, 323 cases from that path alone take 3,230 seconds in expectation under stationary independent routing. Active probes may fill it faster but can shift the input distribution. Measure the difference.

- Precommit a time limit, GPU-second limit and acceptable false stops with a workload owner. Compare equal case counts **and** equal GPU-seconds. Report wall time to a decision, HOLD rate, healthy veto, erroneous promotion and exposed candidate cases. Include the common-path case where traffic sampling wins.
- Compare one sample per independent block with naive row-level counting on frozen burst traces. Include shared failures, a missing cell, new sessions on the same cache entry, delayed evidence and a defect outside the cell taxonomy. Publish all test scenarios and report uncertainty across independent runs.
- Fit costs on pilot data only. Compare fixed plans against a cost-aware design that minimizes the largest cell miss probability under the measured budget. If extra probes provide no advantage over the simple pooled rule on held-out workloads at matched cost, drop the extra complexity.

## Study 4 · shadow integration and recovery

SparkDeploy currently checks routing and health using stable IDs. Two successful windows over the same IDs do not automatically supply two independent panels. A separate observer would bind a release, stage, policy and reference to one preassigned panel. Existing operational checks keep veto authority. This directory neither starts the lab nor changes the controller.

| Owner | Responsibility | Stop condition |
|---|---|---|
| Workload team | Define the adverse outcome and cell taxonomy | Changed semantics or missing reference |
| Platform | Freeze a panel, isolate retries, enforce deadlines and record decisions | Wrong release, membership gap or repeated look |
| On-call | Inspect coverage, pause and verify restoration | Contradictory evidence or unknown host state |
| Independent reviewer | Reproduce from the frozen inputs and try an unseen failure | Different result or unsupported independence assumption |

Test interruption at every batch boundary, duplicate delivery, late telemetry from a previous release, conflicting results and controller restart. A second operator must reconstruct the same result without access to a live service. An exception would require a named owner, reason, expiry and a bounded rollback plan. An agent may propose an investigation. It may never relax its own thresholds or grant itself an exception.

## Replay contract for the current prototype

Run `./gate local RELEASE EPOCH ROSTER.csv` or `./gate combined RELEASE EPOCH ROSTER.csv` with newline-terminated ASCII rows on standard input, including this exact header.

```csv
release,epoch,cell,session,reference,observed
trial,1,0,s001,1,1
```

Prepare the trusted roster separately before collecting candidate evidence. It uses the same header with one row per planned session, reference equal to observed, and no duplicates. The gate requires each incoming ID, cell and reference label to match this roster. Only a complete panel can decide. Fields are unquoted, with no spaces. Release and session are 1–64 characters from ASCII letters, digits, underscore and hyphen. Epoch is a canonical positive unsigned integer. Cells run from 0 through 7. Labels are binary. One globally distinct session contributes one comparison. Exact redelivery within a panel is idempotent. A conflicting result invalidates the panel. Inputs are bounded at 256 bytes per record before LF and 16 times the panel size in total data rows.

| Mode | Required sessions per cell | Maximum differences per cell | Maximum overall |
|---|---:|---:|---:|
| local | 229 | 4 | 14 for comparison only |
| combined | 323 | 6 | 19 enforced |

Exit 0 means PROMOTE, 1 means ROLLBACK and 2 means HOLD. The `pooled` field is a comparison. Missing coverage, excess unique cases, malformed inputs, conflicting reuse and stale identity with respect to the supplied arguments cause HOLD. Save a partial stream externally and replay it alongside the remaining rows after a pause, with only one header.

The prototype trusts its caller to select the expected epoch, release, policy and case roster. It cannot authenticate a producer, establish wall-clock freshness, detect substitution of the entire trusted roster or prove statistical independence. A production observer would need a trusted roster and deadline, an append-only decision record and a single durable commit per stage. Fail closed on process errors or invalid output. Never translate this research CLI directly into a live release action.
