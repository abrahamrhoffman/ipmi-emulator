# Operating the two-node IPMI lab

Run `./labctl` from the repository root. The launcher needs Python 3.8 or newer, OpenSSH, rsync and key-based SSH access to both Sparks. It runs Docker on the Sparks. The SSH account controls the VMs, deployment credentials and administrator API, so grant it only to lab administrators.

| Node | SSH target | LAN+ endpoint | Guest |
| --- | --- | --- | --- |
| `node-arm-01` | `spark0` | `192.168.1.142` UDP 9624 | AArch64, KVM, 8 vCPUs, 24 GiB RAM |
| `node-x86-01` | `spark1` | `192.168.1.147` UDP 9623 | x86-64, QEMU TCG, 4 vCPUs, 16 GiB RAM |

Each VM has a sparse 128 GiB disk. Reserve space for disk growth, Docker builds and, on Spark 0, the guest and provisioning images. The worker requires 4 GiB of available memory beyond the VM allocation before starting it. The hosts need ARM64 Linux, UID 1000 for the lab user, Docker with Compose, KVM, TUN, WireGuard and VXLAN support. Their private interfaces use `172.16.101.1` and `172.16.101.2` and must pass UDP 51888 between them.

## Configure your hosts

The launcher uses the SSH aliases `spark0` and `spark1`. Set them up in your SSH config or put your SSH destinations in `.lab-hosts` at the repository root, one per line in that order. Git ignores this file and the launcher keeps it on the client.

```text
labuser@spark0.example.org
labuser@spark1.example.org
```

Set `IPMI_ADDRESS` in [arm.env](../config/arm.env) and [x86.env](../config/x86.env) to the LAN IPv4 address of each Spark. The table and commands in this guide use the example addresses. The launcher derives the dashboard URL from the ARM address. Keep these services on a trusted network.

The [network rules](../deploy/net/network) allow access from `192.168.1.0/24`. If your trusted LAN differs, change both LAN rules before starting. The direct link requires the addresses above and an MTU large enough for WireGuard and VXLAN overhead. Keep the private management and PXE subnets separate from existing routes. Startup tests a 1,500-byte IPv4 packet between the PXE bridges.

## First deployment

1. Verify the SSH host keys against trusted fingerprints and configure key-based access. Run `./labctl doctor`. This checks both SSH connections, host addresses, required commands, Docker and the device files. It prints available memory and disk space. Resolve any failure before starting a build.
2. Run `./labctl up`. This synchronizes source, creates missing credentials, exchanges peer keys over SSH, builds images, prepares Debian and Ironic Python Agent assets on Spark 0 and starts both stacks. Both hosts need outbound access for the first build. The guests use an isolated provisioning network. Readiness checks cover the management tunnel, LAN+ power status, Ironic and the HTTPS dashboard.
3. Check `./labctl status` and `./labctl power all`. A fresh installation can report `absent` in Ironic and powered-off VMs. Both BMCs should respond before a guest boots.
4. Run `./labctl deploy all` when both virtual disks may be written. **Provisioning cleans disk metadata and installs Debian 13.** The launcher submits one job per node. Cloud-init installs checksum-verified Debian IPMI packages from the private provisioning service. The launcher waits for cloud-init, supplies missing packages over SSH and checks the running OS and KCS interface. Keep both stacks running until the jobs finish. Use a second terminal to watch `./labctl status` and `./labctl jobs`.
5. Run `./labctl verify all` and `./labctl test all`. Verify checks Ironic's recorded architecture, MAC, UEFI boot mode, disk and power state. Test makes live LAN+ reads, compares guest KCS identity with the BMC, checks graphics and runs the GPU and TPU calculations inside each guest. It leaves power, boot flags and faults unchanged.

For unattended setup, `./labctl up --deploy` combines steps 2 through 4. To stage a build without starting services, `./labctl build` includes source sync, key creation and image builds. `./labctl sync` copies source and node configuration only. A sync can update files mounted by running containers. Apply updates with `./labctl up` during an idle period because changed services can restart.

To inspect the Ironic transitions on one fresh node, run each command after the previous one succeeds.

```sh
node=node-arm-01
./labctl enroll "$node"
./labctl inspect "$node"
./labctl provide "$node"
./labctl deploy "$node"
./labctl verify "$node"
```

Enrollment reaches `manageable`. Inspection boots the agent and returns to `manageable`. Providing the node cleans disk metadata and reaches `available`. Deployment writes the image and reaches `active`. The CLI's `deploy` runs missing stages automatically on a fresh node. On an already active node it leaves the disk image in place and runs the guest installer and checks again. Power that guest on first. For a deployment made through the dashboard, run `./labctl install-guest-tools NODE` to repeat the package and guest checks over SSH. See [Ironic provisioning](../deploy/ironic/README.md) for image provenance and service-level diagnostics.

## Dashboard, BMC and guest access

`./labctl dashboard` prints the dashboard URL and opens it when stdout is a terminal. Run `./labctl ca > "$HOME/ipmi-lab-ca.crt"` over the trusted SSH connection. Import the lab CA into your browser's trust store before entering a password. To verify HTTPS with curl without changing the system trust store, use the following commands.

```sh
ca=$(mktemp)
trap 'rm -f "$ca"' EXIT
./labctl ca > "$ca"
curl --noproxy '*' --cacert "$ca" -fsS https://192.168.1.142:8443/health
```

`./labctl credentials` prints all web and IPMI passwords on an interactive terminal. Keep recordings and screen sharing off. The dashboard supports read-only `viewer`, operational `operator` and `admin` accounts. Faults, undeployment and CUDA comparisons require `admin`. The separate IPMI user named `operator` has BMC administrator privileges. The LAN+ service accepts encrypted IPMI 2.0 cipher suite 3. Keep it on the trusted lab subnet.

```sh
./labctl bmc all
./labctl inventory all
./labctl sensors all
./labctl events all
./labctl history node-arm-01
./labctl ipmi node-arm-01 mc info
./labctl ipmi node-x86-01 sensor list
./labctl ipmi node-x86-01 chassis bootparam get 5
```

The first five commands return JSON through the controller. `inventory` is the BMC's FRU data. `events` reads the persistent system event log (SEL). `history` returns up to 120 recent sensor samples. The `ipmi` command runs ipmitool over loopback on the selected Spark using a mounted password file and returns plain text. It bypasses the controller's job lock. Use the controller for changes so that Ironic and a manual power command cannot race. To test the published LAN endpoint separately from an authorized client, use ipmitool's password prompt.

```sh
ipmitool -I lanplus -C 3 -H 192.168.1.142 -p 9624 -U operator -a power status
```

`./labctl console NODE` opens serial-over-LAN (SOL). Press Enter, then type `~.` to disconnect. Close a browser SOL session before opening another. An abandoned session can be released with `./labctl ipmi NODE sol deactivate` after checking nobody is using it.

`./labctl ssh NODE` opens a Debian shell through Spark 0. The SSH helper pins the first host key per Ironic deployment. A key change during the same deployment warrants investigation. Compare the fingerprint with the guest's serial console before changing any trust record. No guest SSH port is published on the LAN.

```sh
./labctl ssh node-arm-01 'uname -m && cloud-init status && systemctl is-active ipmilab-guest'
./labctl ssh node-x86-01 'sudo ipmitool -I open mc info'
```

## Power, boot and faults

Use `./labctl power NODE` for live power status and `./labctl boot NODE` for IPMI boot parameter 5. Both accept `all`. A power write waits for the worker's QEMU state and checks a new LAN+ reading. Ironic can take longer to update its own power record. A powered-on VM may still be booting.

```sh
node=node-arm-01
./labctl power "$node" soft
./labctl boot "$node" disk
./labctl power "$node" on
./labctl power "$node"
./labctl boot "$node"
```

`soft` requests guest shutdown over ACPI. If the guest ignores it, inspect the console before using `off`. Hard power-off, `reset` and `cycle` can lose unsaved data. A `disk` or `pxe` override applies at the next launch and is then consumed. Add `--persistent` to select a default across launches. `./labctl boot NODE none` clears overrides and restores disk-first boot. Only select PXE when the provisioning service has a boot plan for the node.

Fault injection changes simulated readings. The supported values are `fan-failure`, `cpu-overheat`, `power-supply`, `memory-error`, `disk-failure`, `gpu-overheat`, `gpu-unavailable` and `tpu-unavailable`. The two unavailable faults also block their associated workloads. Faults accumulate and persist. `clear` removes all faults on that node. Review the current list first so that clearing a test does not remove another operator's scenario.

```sh
node=node-arm-01
./labctl status "$node"
./labctl fault "$node" fan-failure
sleep 2
./labctl sensors "$node"
./labctl events "$node"
./labctl fault "$node" clear
sleep 2
./labctl events "$node"
```

Check for fan threshold assertion followed by deassertion in the SEL. To exercise numeric kernels without a VM, use `./labctl workload NODE gpu-add --selftest --seed 7`. Omit `--selftest` for the guest path. `--compare-cuda` starts the optional CUDA worker on that node before running a GPU calculation. `./labctl cuda up` starts it on both Sparks. `./labctl cuda down` removes both optional workers and their sockets. See [accelerator checks](accelerators.md) for limits and expected results.

## Physical Spark experiments

Use Python 3.10+ on the client. The commands below inspect the lab and the two physical Sparks. They leave guest power and storage alone, use the existing SSH trust and keep model downloads and container launches out of preflight.

```sh
./labctl status
./labctl jobs
./labctl readiness
./labctl qualify doctor --json
./labctl rollout doctor --live --json
```

`readiness` and authenticated `GET /api/v1/readiness` return `{"ready":true,"blockers":[]}` when both workers match the expected identities, Ironic reports known idle states with no maintenance or pending transitions, and the entire job table contains only terminal states. A successful query can return `ready: false`. Check the boolean and read `blockers`. The recent jobs list alone can miss an older running operation. Guests may be absent or powered off.

Use **Hosts → Check readiness** in the dashboard for the same snapshot. The dashboard has no access to the client's SSH inventory, signing key or local reports. The tool-specific doctor commands also check physical hardware or host identity and Docker. If the web controller predates the endpoint, the updated launcher runs the same probe from stdin over SSH inside the web container with a read-only database connection. The API and dashboard panel become available after the next idle-window `./labctl up`.

| Task | Command | Effect |
| --- | --- | --- |
| Compare inference | `./labctl qualify run --live` | Launch paired vLLM trials on both physical GPUs. Images and public model files may be downloaded. |
| Inspect a completed run | `./labctl qualify status RUN_ID --json` | Verify the local evidence checksum and return the saved verdict. |
| Approve a candidate | `./labctl qualify promote RUN_ID` | Update the local approval history after a full live pass. |
| Review a routing change | `./labctl rollout plan --json` | Validate the policy locally and print the stages and digests. |
| Stage the policy | `./labctl rollout run --live --pause-after 1` | Build isolated routing services and stop after the first verified stage. |
| Inspect a release | `./labctl rollout status --live --json` | Read the last journaled state without polling the hosts. |

A SparkQual run measures an image, model and workload. The default SparkDeploy policy also changes the batch limit, and its Go service measures synthetic routing over loopback. Approval of one never starts or approves the other. `qualify rollback` restores a previous local approval. `rollout rollback --live` restores and checks the baseline on the routing services. Follow it with `rollout remove --live` before shutting down the lab if the services are no longer needed. They run outside the VM Compose stack.

Readiness is a snapshot. Coordinate with other operators before provisioning guests, starting CUDA workers or scheduling experiments. The launchers share a lock at `~/.cache/ipmilab/spark.lock` to prevent simultaneous qualification and rollout on the same client account. Other clients and Ironic can still start work. Status, pause and emergency rollback remain available. Use the same client and state directory throughout a release.

Both namespaces preserve the tool's exit status and accept `--json` after the subcommand. See [SparkQual](../spark-qual/README.md) for replay and confidence limits and [SparkDeploy](../spark-deploy/README.md) for promotion, pause and recovery. The launcher only syncs lab service files. The clients send worker code over SSH and store results locally.

## Noninteractive checks

The launcher uses SSH batch mode. Controller commands authenticate inside the web container and verify the local CA. They write JSON results to stdout, job progress to stderr and return a nonzero exit status on failure. A successful status query can describe an offline node. Check the returned state or use `test` for a pass/fail result. The following example needs no password file on the client.

```sh
set -eu
./labctl doctor
./labctl status > lab-status.json
./labctl verify all > lab-inventory.json
./labctl test all > lab-results.json
```

`./labctl jobs` shows the latest 25 jobs. A node may have one controller job running at a time. The two nodes can progress independently, so a command targeting `all` may succeed on one and fail on the other. Check both states before retrying. `credentials`, `console`, an interactive guest shell and `destroy` require a terminal. `up`, `build`, `logs` and direct ipmitool commands produce human-readable output.

To test launcher orchestration and CUDA socket handling offline, run `python3 -B tests/launcher_smoke.py` with Python 3.11 or newer on the client. This test uses temporary files and stand-ins for SSH and Docker. On either Spark, `cd ~/ipmi-emulator/source` and run `python3 -B tests/bmc_smoke.py` to exercise OpenIPMI and ipmitool in a disposable network-isolated container.

## Recovery and cleanup

| Symptom | What to check |
| --- | --- |
| Build or download fails | Read `~/ipmi-emulator/logs/*-build` on the affected Spark. Check disk space and outbound HTTPS. For a checksum mismatch, verify the upstream release and the pinned hashes before replacing cached files. |
| Readiness fails | Run `./labctl doctor`, `./labctl logs labnet` and `./labctl logs bmc`. Check both private addresses, peer connectivity, configured port bindings and the latest `~/ipmi-emulator/logs/ready`. Spark 0 also requires Ironic and web health. |
| CLI disconnected, HTTP 409 or interrupted job | Check `./labctl jobs`, `./labctl status` and `./labctl power all`. Closing SSH can leave Ironic running. Wait for `target_provision_state` to clear or a reported failure before retrying that node. |
| Stuck in inspection, cleaning or deployment | Read `ironic.last_error`, `./labctl logs ironic` and the node's console. `clean wait` and `wait call-back` can be normal during boot. Fix the cause before retrying `inspect` on an `inspect failed` node. Avoid manual power changes during an active operation. |
| Active guest fails SSH or workload tests | Check power, console, `./labctl logs spark1 worker` or the corresponding Spark 0 logs. Check cloud-init and the guest service with SSH. If only package installation failed, rerun `./labctl install-guest-tools NODE`. |
| Key conflict during bootstrap | Compare the two hosts' lab state and restore matching credentials from the same backup. The exchange script refuses to replace conflicting keys. |

Treat logs and console output as sensitive. Provisioning can include short-lived tokens. To inspect one service, use `./labctl logs spark0 web` or `./labctl logs spark1 accel`. Each invocation returns up to 120 recent lines per service.

Before stopping, wait for running jobs and save guest work. `./labctl down` stops both stacks and retains disks, credentials, Ironic state, BMC logs and boot settings. `./labctl up` restarts the stacks. Guests whose desired power state was on can restart. For a consistent backup, stop both stacks and capture both `~/ipmi-emulator` directories together, preserving ownership, permissions, sparse disks and hard links. Protect the backups as credentials.

To discard one deployed guest, run `./labctl undeploy node-arm-01 --confirm node-arm-01` with the intended name in both positions. This returns the node to `available` and cleans disk metadata. It does not securely erase the underlying storage. Use `deploy` to provision it again.

**`./labctl destroy` permanently removes both lab disks, credentials, databases, cached guest images and logs.** It requires a typed confirmation and stops both stacks before deleting state. Source trees, the QEMU source archive and Docker images remain on the Sparks. A fresh installation generates new passwords, a new CA and new guest SSH keys.

## How the lab works

- [OpenIPMI 2.0.39](https://github.com/cminyard/openipmi/tree/v2.0.39) runs `ipmi_sim` in each BMC container. A [local module and patch](../native/openipmi/) connect chassis and boot commands to the VM supervisor and restrict LAN sessions to encrypted RMCP+ cipher suite 3. Each BMC has a FRU, eight sensor records and a persistent system event log.
- [QEMU 11.1.4](https://download.qemu.org/qemu-11.1.4.tar.xz) connects the guest KCS device to that same external BMC. The [supervisor](../src/lab/worker.py) starts QEMU paused, checks QMP, applies firmware boot order and consumes one-time overrides after vCPUs start. ARM uses PCI KCS and a UEFI iPXE application. x86 uses ISA KCS and OVMF network boot.
- [Ironic 39.1.0](https://pypi.org/project/ironic/39.1.0/) runs on Spark 0 with SQLite, dnsmasq, iPXE and Ironic Python Agent 13.0.1. Its IPMI driver controls both VMs through the private network. The [provisioning guide](../deploy/ironic/README.md) documents image sources, checksums and transitions.
- The [controller](../src/lab/api.py) serves HTTPS, a live event stream and an interactive serial console. It records jobs and 24 hours of simulated sensor history in SQLite. Each node accepts one controller operation at a time. The SSH launcher calls this same API for managed operations.
- The [accelerator tests](accelerators.md) send fixed kernels from the guests to CPU-backed JAX Pallas interpreters on their own Spark. An optional CUDA worker repeats GPU arithmetic on the physical GB10. Graphics verification uses a software-drawn VirtIO DRM buffer. There is no GPU passthrough or hardware TPU.

## Network and trust

The [network container](../deploy/net/network) on each host admits LAN+ and the Spark 0 dashboard from `192.168.1.0/24`. Use this lab on a trusted LAN. Treat the two guests as mutually trusted. They share `10.77.0.0/24` over VXLAN inside a WireGuard tunnel on the second direct link (`172.16.101.1` and `.2`, UDP 51888). No physical interface joins the guest bridge. Guest DHCP is limited to two MAC addresses and supplies no router. Guest SSH uses a private proxy through Spark 0.

Worker APIs use `10.77.254.1` and `.2` inside the tunnel. The QMP socket, private BMC connections, Ironic endpoints and provisioning services have no published LAN ports. Keep both hosts' `~/ipmi-emulator/secrets`, logs, disk images and backups private. [Validation instructions](validation.md) cover the live tests and remaining limits.
