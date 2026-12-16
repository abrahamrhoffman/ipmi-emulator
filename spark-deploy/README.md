# SparkDeploy

Ship a signed configuration change to two running Go services, pause partway, then roll it back without restarting either process. Each service makes inference routing decisions for a loopback HTTP client. No models, GPUs, external traffic, VM changes or new LAN ports are involved.

**The first failure exercise** exposes ten of 100 request IDs on the first host to a bad policy. Two return HTTP 503. The controller should restore the baseline, verify both hosts and report that the second host never saw the candidate.

## Start from the lab checkout

Use Python 3.10+ on macOS or Linux. From the repository root, inspect the plan offline and check the live hosts without deploying.

```sh
./labctl rollout plan --json
./labctl rollout doctor --live --json
```

The standalone `./spark-deploy/deploy` and portable `python3 ~/Downloads/SparkDeploy.pyz` accept the same subcommands. Both default to the current directory for inventory. Set `--lab-root /path/to/ipmi-emulator` to use another checkout with a launcher that supports [lab readiness](../docs/operations.md#physical-spark-experiments).

**Before a live release** check that the Mac can already SSH to both physical Sparks with pinned host keys and noninteractive authentication. The launcher reads the IPMI project's two-line `.lab-hosts` or falls back to `spark0` and `spark1`. The lab must be online, idle and out of maintenance. Each target needs Linux ARM64, Python 3.10+, Docker access and OpenSSH with Ed25519 signing support. The first build needs disk space and registry access to pull the digest-pinned Go builder. The Mac needs neither Go nor Docker. Use trusted lab hosts and keep the Mac awake.

### Prove containment first

```sh
./labctl rollout run --live --drill
open ~/SparkDeploy/live/latest.html
```

Expected exit **1** and status **ROLLED_BACK**. Look for two errors on spark0 at 10%, zero candidate exposure on spark1, then a clean baseline check on both. The fault is built into the dedicated routing workload. It cannot send faults to IPMI, a GPU or an outside service. To exercise the controller offline, use `./labctl rollout demo --drill` and open `~/SparkDeploy/demo/latest.html`.

### Run a clean release

```sh
./labctl rollout run --live --pause-after 1
./labctl rollout status --live --json
./labctl rollout resume --live
open ~/SparkDeploy/live/latest.html
```

The intentional pause exits **2**. Only resume if the reason is the requested checkpoint or you have corrected a stated preflight problem. For uninterrupted execution use `./labctl rollout run --live`. A successful deployment leaves two isolated containers running at 100% candidate exposure for inspection.

### Restore and clean up

```sh
./labctl rollout rollback --live
./labctl rollout remove --live
```

Rollback restores the baseline policy and checks both services. Removal only accepts a rolled-back release. It checks ownership labels and exact Docker IDs and removes the two lab routing containers. It retains image caches, signing keys, host trust pins, the local journal and run evidence. It leaves the IPMI services, VMs, drivers and networks alone.

## What the gates mean

| Stage | Target | Candidate share on spark0 | Candidate share on spark1 |
|---|---|---:|---:|
| Baseline | Both | 0% | 0% |
| 1 | spark0 | 10% | 0% |
| 2 | spark1 | 10% | 10% |
| 3 | spark0 | 50% | 10% |
| 4 | spark1 | 50% | 50% |
| 5 | spark0 | 100% | 50% |
| 6 | spark1 | 100% | 100% |

Each percentage is a per-host cohort of stable synthetic IDs. Both hosts must clear two consecutive windows of 100 real HTTP route requests after each change. Every response must match the expected revision, cache policy, batch limit and cohort. Any error, missing evidence, mismatch or p95 above 100 ms blocks advancement. These lab thresholds are illustrative. The probe measures loopback routing latency. It cannot establish inference speed, model quality or customer impact.

The baseline disables prefix caching and sets a batch limit of eight. The default candidate enables it and raises that limit to 16. To change the candidate supply `--manifest my-release.json` to plan or run. Validation accepts only these two keys. Fault injection requires an explicit `--drill`.

```json
{"prefix_cache": true, "max_batch": 16}
```

## Controller contract

- **Targets and dependencies.** A stage commits only after both hosts pass. Before each stage the controller checks IPMI health and running jobs. An unsafe lab pauses advancement. It never provisions or powers a guest. The CLI accepts `pause --live` from another terminal at any time during rollout. The controller finishes the current gate before pausing.
- **Recovery.** SQLite stores the manifest, current step, target snapshots and every write intent. An exclusive file lock serializes writers. Status and pause use separate transactions. On resume the controller rechecks the bundle, signer, physical identities, current revisions and request health. A completed write with a lost acknowledgment is rechecked. Unexpected configurations are never overwritten.
- **Rollback.** A failed canary triggers a signed return to the fixed baseline. The controller independently verifies each host. If one target is unreachable, the reachable peer can still be restored. A partial restore reports `recovery_required`. Restore connectivity and rerun `rollback --live`. Only a verified baseline is eligible for another rollout in this lab.
- **Runtime.** A per-host worker builds the same SHA-256-identified three-file Go service bundle on each machine. It pins the service hash and signing public key on first use. The build uses a fixed multi-architecture builder digest, no third-party Go packages and no build-step network. Each runtime uses a non-root user, read-only scratch image, no network beyond loopback, no Linux capabilities, one CPU and a 256 MiB memory limit. Build resources are separate from runtime limits.
- **Trust.** The Mac creates a dedicated, unencrypted Ed25519 key inside the private mode directory. Only the public key and signed payloads go to the hosts. The signature covers the target, service digest, predecessor, sequence, configuration and revision. A monotone sequence blocks stale writes. The service checks the content hash and compare-and-swap predecessor. Keep the signing key private. Existing SSH and Docker access are trusted. An administrator with access to either machine can change its trusted code or keys. The service build has no external attestation.
- **State.** The journal, key and reports live under `~/SparkDeploy/<mode>`. Worker metadata lives under `~/ipmi-emulator/sparkdeploy/live/<node>` on the Sparks. Use the original key, client version, inventory and state directory across launches. A changed service bundle or signer is rejected. Live targets are pinned by a hash of the Linux machine ID and the Ed25519 SSH host public key at `/etc/ssh/ssh_host_ed25519_key.pub`. The two reference Sparks share a machine ID. Verify host key changes before attempting recovery. Finish releases created by an earlier client with that client. Do not delete state to bypass a mismatch. The runtime configuration is in memory. A container restart loses it. Roll back to restore the pinned baseline if resume reports drift.

## Agents, operators and CI

Use `--json` on any command to get a single JSON document. Give `run` a unique `--request-id` for retryable submissions. The same ID with the same manifest retrieves the recorded run, even after rollback. A conflicting manifest is rejected. To deploy again choose a fresh ID. The common state directory and single controller are the coordination boundary.

| Exit | Meaning |
|---|---|
| 0 | Promoted or administrative operation succeeded |
| 1 | Rollout was rolled back, including the deliberate drill |
| 2 | Paused or unfinished rollout, or a CLI syntax error |
| 3 | Recovery required, configuration error or command failure |

`status` reports the last journaled observation without polling targets. The static report and Prometheus textfile are refreshed when a mutating command returns. Look under the selected mode for `latest.html`, `latest.prom` and `<run_id>/events.json`. Capture the promoted report before manual rollback if you want a separate snapshot. Historical events survive later changes.

### Reproduce the build

From the `spark-deploy` directory, run the following.

```sh
python3 -B -m unittest discover -s tests -v
python3 -B build.py
(cd service && go test -race ./...)
```

The build prints the portable archive SHA-256. The hosted workflow checks the existing IPMI launcher, builds the Go service for Linux ARM64 and runs `python3 -B tests/docker_acceptance.py` on disposable x86-64 and ARM64 Linux Docker hosts. Each host starts two isolated local containers, checks fault containment, retries the same request, pauses, resumes, promotes, rolls back and removes the containers. The workflow uses no LAN access or secrets. The `--docker` mode is reserved for disposable test runners.

### Operating limits

This is a single-controller deployment lab. It has no continuous watchdog after the process exits. A disconnected Mac leaves the last applied configuration in place. Use status, then resume or roll back from the same state directory. Rollouts change a running service's configuration. They do not upgrade arbitrary binaries, serve model traffic, or orchestrate a production cluster. Keep untrusted pull-request jobs away from LAN credentials.

[IPMI operations](../docs/operations.md) · [Go builder manifest](https://github.com/docker-library/repo-info/blob/master/repos/golang/remote/1.26-alpine.md)
