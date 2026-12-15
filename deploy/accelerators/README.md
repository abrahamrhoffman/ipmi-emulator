# Accelerator workers and the guest agent

The host runs JAX Pallas 0.12.1 on CPU. QEMU exposes a separate virtio-serial port for each simulated accelerator. A Linux guest can submit a fixed workload and verify every output element without network access or third-party Python packages. The optional CUDA container repeats a GPU job on the local GB10 and checks the complete output digest.

| Workload | Execution | Verification |
| --- | --- | --- |
| `gpu-add` | Pallas GPU interpreter, two 16 × 128 inputs | Exact NumPy sum |
| `gpu-matmul` | Pallas GPU interpreter, 16 × 128 times 128 × 128 | Exact NumPy product |
| `tpu-matmul` | Pallas TPU interpreter, same input shapes | Exact NumPy product |
| `graphics` | Guest software rasterization into a mapped virtio-gpu DRM buffer | Byte-for-byte 64 × 64 triangle readback and a known SHA-256 |
| `kcs` | Linux IPMI Get Device ID over `/dev/ipmi0` in the guest | Completion code, response type, device ID and IPMI version |

The numeric inputs are seeded, bounded integers represented exactly in float32. The host and guest independently calculate the answer. Checksums use row-major little-endian int32 output. A successful CUDA comparison requires identical bytes. The guest sees a virtio graphics device and two data ports. It has no CUDA or TPU device driver ABI. Latency includes IPC and interpreter startup, so it does not predict hardware performance.

## Check the Docker images

Run these commands from this directory as the lab user (UID 1000) on a Linux Docker host.

```sh
docker build -t ipmilab-accel:local .
python3 -B smoke.py
```

For GB10 systems with NVIDIA CDI enabled, add the comparison image.

```sh
docker build -f Dockerfile.cuda -t ipmilab-cuda:local .
python3 -B smoke.py --cuda
```

The smoke test creates disposable containers and a private directory, substitutes Unix sockets for QEMU serial ports, and checks guest submission, fault handling, invalid requests and result verification. To test all five operations against an existing VM, run `python3 -B smoke.py --guest-socket ~/ipmi-emulator/state/run/workload.sock` on its host. Append `--cuda` for hardware comparison when the CUDA service is up.

To initiate each job from the guest itself, run these commands inside it as root.

```sh
systemctl is-active ipmilab-guest
ipmilab-guest gpu-add --seed 7
ipmilab-guest gpu-matmul
ipmilab-guest tpu-matmul
ipmilab-guest graphics
ipmilab-guest kcs
```

## Control socket

The controller sends one JSON line per connection to `/state/run/workload.sock`. Responses contain `ok` and either a result or `error`. A 95-second client deadline covers startup, interpreter execution and guest verification.

```json
{"op":"status"}
{"op":"selftest","device":"gpu-matmul","seed":7,"compare_cuda":true}
{"op":"guest","device":"tpu-matmul"}
{"op":"guest","device":"graphics"}
{"op":"guest","device":"kcs"}
```

`selftest` runs numeric workloads without the VM. `guest` asks the agent to submit and check the operation. A seed ranges from 0 to 255 and defaults to 1. GPU comparisons default to off and require the operator to request them, `IPMILAB_CUDA=1`, and the CUDA service on the same host. Only that container gets a GPU device. The service accepts two compiled kernels for compute capability 12.1. It never executes guest code.

A value of 1 in `/state/sensors/gpu_fault` or `tpu_fault` blocks the corresponding accelerator. Graphics uses the GPU fault flag. KCS stays independent so operators can diagnose failures. If the agent reports offline, check the service journal, both `/dev/virtio-ports/org.ipmilab.*` devices and both host sockets. The Linux guest needs `virtio_console`, `virtio_gpu`, `ipmi_si` and `ipmi_devintf`.
