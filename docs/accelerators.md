# Accelerator and in-band IPMI tests

The lab runs fixed GPU and TPU kernels on the host CPU using JAX Pallas 0.12.1. The guest submits work over two virtio-serial ports. It needs Python 3 and the Linux device drivers, with no Internet connection. An optional Docker worker repeats the GPU calculation on the host's NVIDIA GB10.

| Device | Operation | Pass condition |
| --- | --- | --- |
| `gpu-add` | Add two 16 × 128 arrays | All 2,048 outputs match |
| `gpu-matmul`, `tpu-matmul` | Multiply 16 × 128 by 128 × 128 | All 2,048 outputs match |
| `graphics` | Draw a 64 × 64 triangle into an offscreen virtio-gpu DRM buffer | Readback matches the test pattern byte for byte |
| `kcs` | Send IPMI Get Device ID through `/dev/ipmi0` | Valid response and completion code, with IPMI 2.0 reported to the controller |

## Run the checks

From the repository root, target `node-x86-01` on Spark1 or `node-arm-01` on Spark0. The guest must be running for graphics and KCS.

```sh
./labctl workload node-x86-01 gpu-add
./labctl workload node-x86-01 tpu-matmul
./labctl workload node-x86-01 graphics
./labctl workload node-x86-01 kcs
./labctl workload node-x86-01 gpu-matmul --compare-cuda
```

The comparison flag starts the CUDA service on the selected Spark. `./labctl cuda down` removes the optional workers on both hosts. The web API requires administrator privileges for comparisons.

Inside a provisioned guest, run `sudo ipmilab-guest gpu-add --seed 7`, `sudo ipmilab-guest graphics` or `sudo ipmilab-guest kcs`. The two matrix jobs use the same device names as the table. If a serial channel is offline, check `systemctl status ipmilab-guest` and `/dev/virtio-ports/org.ipmilab.{gpu,tpu}`.

On a Spark, run the [worker smoke tests](../deploy/accelerators/README.md) against an active guest with the following commands. Append `--cuda` when the comparison service is up. Omit `--guest-socket` to test disposable containers with simulated serial connections.

```sh
cd ~/ipmi-emulator/source/deploy/accelerators
python3 -B smoke.py --guest-socket ~/ipmi-emulator/state/run/workload.sock
```

## Request contract and limits

Send a body such as `{"op":"guest","device":"gpu-add","seed":7,"compare_cuda":true}` to `POST /api/v1/nodes/{name}/workloads`. Poll `GET /api/v1/jobs/{id}` using the returned ID. The private worker socket `/state/run/workload.sock` takes one JSON line per connection. It also accepts `{"op":"status"}` for channel readiness. Use `selftest` for host-only numeric checks and `guest` for end-to-end verification. Seeds range from 0 to 255 and default to 1.

The host compares Pallas output with NumPy. The guest independently computes the reference and checks every value. Seeded integer inputs keep float32 arithmetic exact. A CUDA comparison requires matching SHA-256 digests of row-major little-endian int32 output. A fault flag blocks jobs for that device. KCS remains available during GPU and TPU faults.

Only the optional comparison container receives GPU access. It accepts two precompiled kernels. Guests cannot upload code or request CUDA directly. NVIDIA [does not support GPU passthrough on Spark](https://docs.nvidia.com/dgx/dgx-spark/support.html#passthrough-virtualization-support). These checks cover arithmetic, serial transport and software framebuffer access. They provide no vendor driver ABI, cycle-accurate timing or proof of 3D acceleration.

## Verified results and licenses

On December 15, 2026, both Ironic-deployed Debian 13 guests passed all five checks against the external OpenIPMI controllers. Both GPU kernels matched their local GB10, and the CPU-only runs passed again with the CUDA workers disabled. See [lab validation](validation.md) for the test conditions.

The upstream licenses are [JAX Apache 2.0](https://github.com/jax-ml/jax/blob/jax-v0.12.1/LICENSE), [NumPy BSD](https://github.com/numpy/numpy/blob/v2.5.5/LICENSE.txt) and [QEMU GPL and component licenses](https://www.qemu.org/docs/master/about/license.html). The optional CUDA build uses the [NVIDIA CUDA Toolkit license](https://docs.nvidia.com/cuda/eula/index.html).
