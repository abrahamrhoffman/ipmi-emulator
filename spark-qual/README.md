# SparkQual

Run an inference change on two DGX Sparks, reproduce the result, and decide whether the candidate clears the same bar on **each** GPU. A Mac coordinates the run over the IPMI lab's existing SSH aliases. The benchmark and server run together inside a temporary, network-isolated vLLM container on each physical Spark.

The included experiment changes just one setting. The baseline disables prefix caching. The candidate enables it. They use the same ARM64 vLLM image, the same pinned Qwen2.5 0.5B Instruct weights and the same prompts with a shared prefix. This tests a specific optimization under a repeated-prefix workload. It does not characterize all inference traffic.

## Start in VS Code

From the repository root on the Mac, use Python 3.10+ and OpenSSH. No Python packages, Docker installation on the Mac or new SSH keys are required.

```sh
cd spark-qual
./qualify demo --scenario regression
open results/demo.html
```

This intentional failure exits 1 and should show a **simulated 15% throughput loss on spark1**. Use `./qualify demo` for a clean pass and `--scenario noisy` or `--scenario wrong-answer` to exercise other outcomes. Demo runs never qualify hardware.

### Run on the two Sparks

Use trusted, idle hosts. A full experiment launches 12 sequential vLLM containers per Spark, one at a time. Initial image pulls and model downloads can take a while. Keep the Mac connected and awake. The preflight checks lab status and jobs, GPU identity, available RAM, active compute processes and Docker access. It does not stop existing workloads.

```sh
./qualify doctor
./qualify run --live
open results/live.html
```

A shorter first check is `./qualify smoke --live`. It runs each configuration once per host. A healthy smoke run exits **2** because one pair cannot qualify a release. The full run always starts with new measurements. To include the existing guest integration suite, add `--verify-lab` if both guests have been provisioned and are ready. There is no need to run `labctl up`, enable passthrough or change the VM configuration.

If using a **separate Git worktree**, run from the original IPMI checkout. This preserves the active checkout and uses its existing local inventory and labctl.

```sh
git fetch origin feature/spark-qualification &&
git worktree add --detach ../ipmi-sparkqual FETCH_HEAD &&
../ipmi-sparkqual/spark-qual/qualify run --live --lab-root "$PWD"
```

For subsequent runs omit the first two lines. The report is in `../ipmi-sparkqual/spark-qual/results/live.html`. Use the same `--lab-root` on subsequent live replays. With a custom profile or results directory, pass absolute paths because the launcher changes to the spark-qual directory.

### Single-file launcher

If you have the portable build in Downloads, you can keep your current VS Code branch. From the original IPMI repository root, run the following.

```sh
python3 ~/Downloads/SparkQual.pyz run --live
open ~/SparkQual/results/live.html
```

Use `doctor` in place of `run --live` for preflight alone. The portable build requires the lab checkout for hardware work. It reads the current directory or an explicit `--lab-root`. Results default to `~/SparkQual/results`. Adjust the report's replay command if you moved the launcher or used a custom results directory or lab root.

To reproduce the portable build, run `python3 build.py` from `spark-qual` in a clean checkout. The command prints the SHA-256 of `SparkQual.pyz`. The archive includes the workload and Python modules. It omits lab configuration, SSH keys and past results.

## What runs where

- **Client** reads the existing `.lab-hosts` in the lab root, or uses `spark0` and `spark1`. Two persistent SSH pipes send the worker code and JSON. No daemon, remote checkout, public port or new SSH trust is needed. The launcher reads labctl status and jobs when labctl exists. It refuses an offline worker, a node in maintenance or active lab provisioning. Raw lab output, credentials and SSH destinations are excluded from normal run manifests. Avoid simultaneous provisioning while benchmarking.
- **Each Spark** must be an ARM64 GB10 system with Python 3.10+, Docker, the NVIDIA container runtime and a compatible driver. The SSH account must already be able to run Docker. It should have at least 35 GiB free on the Docker filesystem for a new image, 3 GiB for the model cache and available unified memory above 20% of system RAM plus 10 GiB. The memory check is a guard, not a hard reservation. The launcher refuses to compete with an existing GPU compute process. It never shuts down the lab's optional CUDA worker.
- **Preparation** pulls missing images through Docker and downloads seven public files from Hugging Face on each Spark. Tags use the locally cached image if present. The tool verifies the weights' published SHA-256 and checks all model file hashes and image content IDs across hosts. For a release use an immutable ARM64 image digest. Weight files and a lock live under `~/ipmi-emulator/sparkqual`. The model directory mounts read-only. Docker caches remain for future trials.
- **Measurement** uses Docker's isolated loopback network with no exposed ports. Only the ephemeral serving container receives access to the GPU. The benchmark uses OpenAI chat-completion event streams from inside that same container via docker exec. A second qualification cannot acquire the same host lock. No VM disks, network devices, RDMA settings, shared Docker services or host drivers are reconfigured.
- **Exit** removes only the randomly named, labeled benchmark containers. After a hard disconnect, inspect `docker ps -a --filter label=org.ipmilab.sparkqual` on the affected Spark. If a stale instance is confirmed idle and belongs to a finished run, remove just that ID with `docker rm -f CONTAINER_ID`. Do not prune shared Docker caches or stop the IPMI project.

## Measure a real build

Build and publish a trusted ARM64 vLLM-compatible image through your normal build process, or load it under the same unique tag on both Sparks. The image must provide the vllm and python3 executables. Record the source commit in your image tag or supply its digest. Compare one change at a time.

```sh
./qualify run --live --candidate-image "$CANDIDATE_IMAGE"
```

This option copies the baseline settings into the candidate, replacing **only the image**. For a different workload, copy `sparkqual/profile.json`, edit both variants and run `./qualify run --live --profile /absolute/path/to/profile.json`. This version supports the listed seven-file, single-safetensors Qwen model layout with an existing chat template. Use only public or synthetic prompts. Exact test responses and local diagnostics appear in saved evidence. A different model requires revised tests. No private credentials or model access tokens are handled.

## Qualification rules

| Signal | Default policy |
|---|---|
| Correctness | Two short, greedy, exact-answer smoke checks per trial, excluding warmups |
| First-token delay | Maximum 10% increase in median time to first nonempty content |
| Decode delay | Maximum 10% increase in median time per output token |
| Output throughput | Maximum 5% loss in generated tokens per second |
| Measurement budget | Six pairs per Spark, four warmup requests then 24 measured requests per trial, concurrency four, 64 generated tokens each |

Each round runs both variants on each GPU in opposite order on the two hosts. The order reverses on the next round. Each trial starts a fresh server. The model, seed, concurrency, prompt order and request budget are fixed. Each host is evaluated independently. Driver and kernel versions are recorded per host. Do not pool results across machines.

Compute a paired log ratio per round, then exponentiate the mean and two-sided Student t interval. Bonferroni adjustment targets 95% simultaneous coverage for the six host-by-metric comparisons. The unit of replication is the paired round. This assumes approximately normal, independent round log ratios. Thermal drift and correlated load can undermine those assumptions. Fix the round count before starting. Increase it in a new experiment if needed, without repeatedly testing until a pass appears.

The defaults are illustrative thresholds. Correctness failures on the candidate block acceptance. An invalid baseline, insufficient data or a confidence interval crossing the limit cannot yield a pass. A lower bound worse than the limit on one host suffices to reject. TTFT and TPOT p99 are diagnostic only. With 24 requests, nearest-rank p99 is the sample maximum. TPOT is an arrival-time average, since a stream chunk can contain several tokens. Correctness checks do not establish model quality or numerical parity on other workloads.

| Exit | Meaning |
|---|---|
| 0 | Pass, or successful administrative command. Only a full live pass can be promoted |
| 1 | Regression or incorrect candidate answer |
| 2 | Inconclusive, including a clean one-pair smoke check. CLI syntax errors also exit 2 |
| 3 | Infrastructure, configuration or replay error |

## Machine-readable results

From the repository root, append `--json` to any SparkQual command. Progress goes to stderr. The command writes one JSON document to stdout. These examples work offline.

```sh
./labctl qualify demo --json
./labctl qualify status RUN_ID --json
./labctl qualify replay RUN_ID --json
```

Use the `run_id` printed by the first command in place of `RUN_ID`. If you used `--results`, specify the same directory for each command. `status` checks the saved run's ID and checksum without contacting the Sparks. A successful read exits 0 even for a failed experiment. Check `verdict` for the original outcome.

Runs, replays and status queries return `run_id`, `mode`, `smoke`, `replay_of`, `verdict`, `report`, `reason_count` and up to eight `reasons` of 256 characters each. The local report contains the full details. `doctor` reports readiness and host aliases. `promote` and `rollback` identify the locally approved run and set `local_only` to true. Command failures before a run is available return an `error` field. CLI syntax errors print usage to stderr.

## Developer feedback and replay

Each completed run writes a timestamped directory in `results/`. Open `report.html` to see uncertainty, per-host comparisons, incorrect answers, prior runs and a replay command. `profile.json` records the actual inputs. `environment.json` records hardware and image identities after setup. `trials.jsonl` accumulates completed trials. `run.json` includes results, per-request samples, timing, package versions and an integrity checksum. Failures before setup may have only a profile and an error report.

```sh
./qualify replay RUN_ID --live
./qualify promote RUN_ID
./qualify rollback
```

Replay a simulation without `--live`. For hardware, replay rejects changes to the harness, device identities, driver, kernel, Docker version, image IDs or model bytes when that prior evidence exists. Use the original checkout and cached or digest-pinned images. Exact latency can vary. For fresh comparisons after a tool or driver update, start a new run.

Promotion only updates a **local** release record in `results/approved.json`. Rollback restores the previous approval in that file. Neither deploys a serving system. Checksums detect accidental changes, not malicious edits. Keep results in a trusted directory.

Use `results/live.prom` with a Prometheus textfile collector. Simulations write `demo.prom` separately. First feedback runs from launcher start through the first balanced pair, including provisioning. GPU hours sum container lifetimes for completed trials, including cold starts. They exclude incomplete and failed trials and do not measure GPU busy cycles. The full history enables tracking time to feedback, regression frequency and GPU consumption. Report latency excludes model startup, checks and warmups.

## Tests and CI

```sh
python3 -B -m unittest discover -s tests -v
```

The hosted CI checks use only fixtures, an HTTP test server and short-lived subprocesses. The local hardware command is suitable for a trusted release runner using its exit status. Never run unreviewed pull-request code on a runner with lab SSH keys or Docker access.

## References

- [NVIDIA DGX Spark vLLM guide](https://build.nvidia.com/spark/vllm/intermediate)
- [vLLM 0.28.0 server arguments](https://docs.vllm.ai/en/v0.28.0/cli/serve/)
- [Pinned Qwen revision](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct/tree/eaa56b503cc0a8a4d15de1dd8bd2a7e95a716be2) and [weights checksum](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct/blob/eaa56b503cc0a8a4d15de1dd8bd2a7e95a716be2/model.safetensors)
- [IPMI lab operations](../docs/operations.md)
