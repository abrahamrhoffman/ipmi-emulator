> **Research branch** · [Canary evidence for inference rollouts](research/canary-evidence/README.md)
>
> Eight predictions changed while the positive rate stayed flat. Run the CPU experiment, inspect the risk calculations or review the [six-week research program](research/canary-evidence/PROGRAM.md).

# IPMI Emulator

Test bare-metal automation on two virtual servers. Power them on with `ipmitool`, watch them boot over serial, or simulate a fan failure and see it appear in the IPMI event log.

Each VM has an OpenIPMI management controller that stays online when the guest is off. OpenStack Ironic provisions both machines over an isolated PXE network without changing your LAN’s DHCP setup.

![IPMI Lab dashboard showing both virtual servers powered on, temperature history and sensor readings](docs/dashboard.png)

## Quick start

The reference setup runs an **ARM64 VM with KVM** on one NVIDIA DGX Spark and an **x86-64 VM with QEMU software emulation** on another. The client only needs Python 3.8+, SSH and rsync.

[Configure the two hosts](docs/operations.md#configure-your-hosts), then start the lab and query a controller before installing an OS.

```sh
./labctl doctor
./labctl up
./labctl ipmi node-arm-01 power status
```

Expect `Chassis Power is off` on a fresh lab. To explore the dashboard, run `./labctl credentials` in a private terminal, [trust the lab certificate](docs/operations.md#dashboard-bmc-and-guest-access), then run `./labctl dashboard`.

## Provision both servers

**First deployment cleans the virtual disks and installs Debian 13.** The last two commands read the same eight sensors over the network and from inside the ARM guest.

```sh
./labctl deploy all
./labctl test all
./labctl sensors node-arm-01
./labctl ssh node-arm-01 'sudo ipmitool -I open sdr list'
```

[Operations guide](docs/operations.md) · [Ironic provisioning](deploy/ironic/README.md) · [GPU and TPU simulation](docs/accelerators.md) · [Test results](docs/validation.md)

## Progressive deployment lab

[SparkDeploy](spark-deploy/README.md) rolls out signed routing changes to a dedicated Go service on each Spark. Run `./spark-deploy/deploy demo --drill` for an offline failure and recovery exercise. Use `./spark-deploy/deploy doctor --live` to check the lab before deploying.
