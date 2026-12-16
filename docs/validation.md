# Lab validation

The original VM and BMC checks ran on the two DGX Sparks on December 15, 2026. The client used SSH for orchestration. [The dashboard screenshot](dashboard.png) was captured in Chromium on Spark 0 with both guests active.

## Spark integration checks on December 16, 2026

The [live example run](examples/2026-12-16/) records the deployment of [`8fba8c3`](https://github.com/abrahamrhoffman/ipmi-emulator/commit/8fba8c3db9f52d595f74d644e2c61eac4880c44f) on both Sparks. It includes guest and CUDA checks, the dashboard readiness panel, routing probes and both vLLM experiments. Verify the saved results offline with `python3 -B docs/examples/2026-12-16/verify.py`.

### Offline checks and CI

Run the offline suites from the repository root. The launcher fixtures need Python 3.11+. The Go service tests require Go 1.22+ and a compiler for race detection.

```sh
python3 -B tests/launcher_smoke.py
python3 -B tests/spark_smoke.py
(cd spark-qual && python3 -B -m unittest discover -s tests)
(cd spark-deploy && python3 -B -m unittest discover -s tests)
(cd spark-deploy/service && go test -race ./...)
```

Both launcher fixtures, 51 SparkQual tests, 28 SparkDeploy tests and four Go tests passed. The combined fixture checks JSON, exit codes, paths with spaces, unavailable readiness, contention, replay and refusal to approve a simulation. The deployment drill returned two errors on the first host at 10% exposure and restored baseline before the second host received the candidate. The clean simulation paused, resumed, promoted and rolled back.

The [SparkQual workflow](https://github.com/abrahamrhoffman/ipmi-emulator/actions/runs/49735762528) and [SparkDeploy workflow](https://github.com/abrahamrhoffman/ipmi-emulator/actions/runs/49735762345) passed on the integrated revision. The latter exercised two real containers on each of the ARM64 and x86-64 hosted runners.

### Checks before deployment

For the [physical preflights](operations.md#physical-spark-experiments), run the following with no active jobs. The optional guest verification requires both guests to be running.

```sh
./labctl status
./labctl jobs
./labctl readiness
./labctl verify all
./labctl qualify doctor --verify-lab --json
./labctl rollout doctor --live --json
```

- Both GB10s reported driver 580.178.04. The Sparks shared a Linux machine ID and had distinct SSH host keys. Both preflights returned `ready: true` after including the public host key in the deployment identity.
- Both guests passed inspection verification, LAN+, KCS, graphics and all three numeric checks with CUDA disabled. VM start times and Ironic deployment timestamps stayed unchanged.
- On Spark 0, `tests/check` passed against a temporary source tree using the existing lab images. The readiness fixture caught a running job behind 27 newer entries. It rejected unavailable Ironic data, unexpected identities and unknown states.
- An isolated HTTPS controller on Spark 0 read the live job database through a read-only mount with startup migrations and collection disabled. Authenticated readiness, desktop and mobile Chromium checks, and role restrictions passed. The running dashboard stayed on its original version. The integrated CLI also passed against that version using the SSH compatibility probe.

Preflight checks readiness only. The subsequent [live run](examples/2026-12-16/) exercised both GPUs and routing services after the dashboard update.

## Repeat the checks

1. Run `./labctl doctor`, `./labctl status` and `./labctl jobs`. Both worker records should be online. Wait until both deployments are active and the guests have finished booting.
2. Run `./labctl verify all`. Review the Ironic inspection results against the table. The reported memory excludes firmware and kernel reservations.
3. Run `./labctl test all`. This reads each BMC over LAN+, checks the guest's KCS identity, verifies a VirtIO graphics buffer and compares the GPU and TPU numerical results. Each node should report `"ok": true`. The CLI allows up to five minutes for Ironic power synchronization and the guest service.
4. Run `./labctl ssh node-x86-01 'sudo ipmitool -I open sdr list'` and repeat for `node-arm-01`. Each guest should report eight sensors. `./labctl sensors all` reads the same records through LAN+.
5. To repeat the native comparison, run `./labctl cuda up` and `./labctl test all`. Both tests should report `"cuda": true`. Run `./labctl cuda down` after the comparison and check `./labctl status` for `"cuda": false` on both hosts.

| Inspected node | CPU | vCPUs | Configured RAM | Local disk | MAC | Firmware |
| --- | --- | ---: | ---: | ---: | --- | --- |
| node-arm-01 | aarch64 | 8 | 24 GiB | 128 GiB | 52:54:00:77:00:11 | UEFI |
| node-x86-01 | x86_64 | 4 | 16 GiB | 128 GiB | 52:54:00:77:00:12 | UEFI |

## Service and browser tests

Run `python3 -B tests/launcher_smoke.py` in the checkout on the client with Python 3.11+. This exercises launcher behavior with stand-ins for SSH and Docker. For the remaining tests, run the following on Spark 0 with the current source synchronized and the lab images built.

```sh
cd ~/ipmi-emulator/source
tests/check
tests/check_guest_assets
tests/browser/check
```

- `tests/check` runs worker, CLI, controller and provisioning fixtures inside disposable containers. It also runs OpenIPMI with a private test configuration and real ipmitool requests. The smoke test covers boot flags, power, the VM transport, SOL, FRU, threshold events, SEL persistence and credential replacement.
- `tests/check_guest_assets` uses the current config drive template and runs the package downloader in verification mode over guest SSH. Each guest downloads its five pinned packages from the private HTTP service and checks their digests. This requires the assets published by Ironic's prepare step.
- `tests/browser/check` checks desktop and mobile layouts, navigation, FRU data and role restrictions. The browser uses loopback with a private CA and skips certificate checks in this fixture. Test CA trust separately with the curl command in [operations](operations.md). The screenshot goes to `~/ipmi-emulator/results/dashboard.png`.
- To include interactive SOL, close any other serial sessions and check that the ARM console is at an empty login prompt. Run `TEST_SOL=1 tests/browser/check`. This sends Enter and requires a fresh login prompt over the WebSocket.

## Observed behavior and scope

- Both nodes booted the Ironic agent, completed hardware inspection and metadata cleaning, and booted Debian from their local disks. During x86 provisioning, Ironic fell back to a virtual hard power-off after the agent exceeded its soft shutdown timeout. The installed Debian guests both passed later ACPI shutdown tests.
- Both guests passed all five checks with and without CUDA. The two 16 × 128 matrix outputs had the same SHA-256 digest on each architecture at seed 1, `068a6ed16ae52a0ea9b5dd4fd06e6024766513855374ecbf098e0a72cbb18e40`. The [accelerator guide](accelerators.md) identifies the device and software boundaries.
- The direct LAN+ endpoints answered from across the LAN. The HTTPS health check passed with the SSH-retrieved CA and the dashboard returned HTTP 401 without credentials. The browser SOL test returned the ARM login prompt. A full-size IPv4 ping with fragmentation disabled passed between the two private PXE bridges.
- Injecting `gpu-overheat` on ARM raised the simulated reading to 98 °C and asserted both high thresholds. Clearing the fault restored 35 °C and deasserted both. The event records survived the stack restart.
- Both stacks stopped and restarted with their existing disks, Ironic records, credentials and BMC history. Repeating `./labctl up --deploy` on the active pair with the updated launcher preserved both QEMU start times and Ironic deployment timestamps.
- Only the Compose project was restarted. Physical host reboot, restore from backup, destructive undeployment and lab destruction were not tested.
- The first installs used the SSH guest-tools installer. The later cloud-init installer passed schema, checksum and in-guest download tests. Running installations were preserved, so a new first boot with that installer remains unverified.
