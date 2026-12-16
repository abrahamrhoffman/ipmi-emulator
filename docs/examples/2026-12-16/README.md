# Two DGX Sparks on December 16, 2026

The lab and both guests passed their checks on [`8fba8c3`](https://github.com/abrahamrhoffman/ipmi-emulator/commit/8fba8c3db9f52d595f74d644e2c61eac4880c44f). SparkDeploy rolled back a faulty policy and promoted the clean one on both hosts. **SparkQual returned `inconclusive`** because the baseline failed an exact-answer check. Inference approval stayed unchanged.

To check the published data offline, run this in the repository root with Python 3.10+ on macOS or Linux.

```sh
python3 -B docs/examples/2026-12-16/verify.py
```

The [verifier](verify.py) compares the reported guest digests across architectures, reconstructs the routing schedule, checks exact answers and recomputes both SparkQual verdicts. The JSON files contain selected fields from the live runs. They omit private host identities, signing details, raw event logs and individual inference request timings. Replay and approval require the original local records.

## Guest and dashboard checks

After `./labctl build` and the [service tests](../../validation.md#service-and-browser-tests), `./labctl up` recreated only the web controller. The two existing guests kept their QEMU start times and Ironic deployment timestamps.

| Guest | Firmware | vCPUs | LAN+ and KCS sensors | Guest checks | CUDA comparisons |
| --- | --- | ---: | --- | --- | --- |
| ARM64 with KVM | UEFI | 8 | 8 on each path | 5/5 | 2/2 |
| x86-64 with QEMU TCG | UEFI | 4 | 8 on each path | 5/5 | 2/2 |

[`labctl verify all` and `labctl test all` results](guests.json) include the five seed-1 digests shared by both architectures. They matched with the optional CUDA workers off and on. The workers compared GPU addition and matrix multiplication against native CUDA. The [guest socket checks](../../../deploy/accelerators/smoke.py) also passed at seed 7. Both optional workers were removed afterward.

All 36 service tests, the isolated BMC smoke test and the guest package checks passed. Chromium verified desktop and mobile navigation, role restrictions and the ARM login prompt over serial. The dashboard's health check passed with the lab CA. Anonymous readiness returned HTTP 401. The signed-in Hosts panel and `./labctl readiness` both reported ready.

![The live Hosts panel showing Ready and the two physical host checks](readiness.png)

## Signed routing rollout

SparkDeploy changed the batch limit from 8 to 16 and enabled prefix caching in two loopback Go services. These services routed synthetic request IDs. They did not serve vLLM traffic. Each gate required two consecutive 100-request windows per host, zero errors, zero mismatches and a p95 of at most 100 ms.

| [Controller run](rollout.json) | Requests | Candidate exposures on Spark 0 / Spark 1 | Errors | Highest window p95 | Final exposure |
| --- | ---: | ---: | ---: | ---: | --- |
| Fault drill | 500 | 10 / 0 | 2 expected | 0.245 ms | 0% / 0% |
| Pause, resume and manual rollback | 3,000 | 650 / 440 | 0 | 0.284 ms | 0% / 0% |
| Uninterrupted release | 2,600 | 640 / 440 | 0 | 0.270 ms | 100% / 100% |

All 61 windows had zero routing mismatches. Exposure counts include repeat probes of the same IDs. The drill returned two HTTP 503s at the first 10% step and restored both baselines. Retrying the same request ID returned the same record. The paused run stopped at 10% / 0%, rechecked both hosts on resume and cleared six gates before the operator rolled back.

After the final release, a direct inspection of each running container confirmed the journaled revision, a read-only filesystem and loopback-only networking. A separate 100-request probe on each host returned 100 candidate decisions with no errors or mismatches. The table excludes these 200 requests.

## Inference qualification

Both physical GB10 GPUs used driver 580.178.04, vLLM 0.28.0 and the same pinned Qwen2.5-0.5B-Instruct weights. The baseline disabled prefix caching and the candidate enabled it. Both ran in temporary containers.

In the [default smoke run](smoke.json), all four trials returned `4` for the arithmetic prompt and `Blue sky` when the required answer was `blue`. A one-pair smoke run cannot qualify a candidate even if every answer passes.

The [full profile](profile.json) clarified the wording of that second correctness prompt before the six-round experiment. The expected answer stayed `blue`. The measured prompts, image, model, concurrency, seed and regression limits stayed fixed. Both correctness questions ran before warmup and timing.

The [full run](qualification.json) finished in 16 min 33 s. Across 24 fresh servers, all 24 arithmetic answers passed and all 24 word checks returned `blue123`. Both variants failed on both GPUs. SparkQual stopped its decision at the invalid baseline and returned exit code 2 without computing confidence intervals. The first failure appears in `gate.reasons` and every answer appears in `rows[].checks`.

Each trial ran four warmups followed by 24 measured requests at concurrency four, generating 64 tokens per request. All 576 measured requests completed, producing 36,864 tokens. The table shows **descriptive medians** across six trials per host and variant. It cannot establish whether prefix caching met the performance limits.

| Host | Prefix cache | Time to first token (ms) | Time per output token (ms) | Output tokens/s |
| --- | --- | ---: | ---: | ---: |
| Spark 0 | Off | 19.01 | 5.603 | 686.88 |
| Spark 0 | On | 19.04 | 5.556 | 691.50 |
| Spark 1 | Off | 16.98 | 5.695 | 677.38 |
| Spark 1 | On | 18.66 | 5.633 | 681.26 |

An isolated approval test used copies of the original smoke and full records. `./labctl qualify promote` rejected each with exit code 3 and left the approval file absent. After the run, both hosts passed GPU preflight with no benchmark containers left. Both routing services still matched the promoted configuration.

## Repeat on hardware

Use the [physical preflight](../../operations.md#physical-spark-experiments) on an idle lab with two active guests. Run each command separately and inspect its result before continuing. The inference commands download public artifacts if needed and start fresh GPU trials.

```sh
./labctl qualify smoke --live --verify-lab --json
./labctl qualify run --live --verify-lab --json --profile docs/examples/2026-12-16/profile.json
```

The profile refers to vLLM by tag. Compare the image ID and registry digest under `images` in [qualification.json](qualification.json) with the new run before comparing results.

The [routing procedure](../../../spark-deploy/README.md#prove-containment-first) starts with a fresh deployment or a verified baseline. The drill exits 1 after automatic rollback. The requested pause exits 2. A complete run leaves both routing services active. Check the journal with `./labctl rollout status --live --json` before making any further changes.
