"""Bridge private QEMU serial ports and a host-only control socket."""

import asyncio
import json
import os
import secrets
import sys
import time

from protocol import LIMIT, RUN, STATE, elapsed, encode, job, read, request_socket, serve

CUDA_ENABLED = os.environ.get("IPMILAB_CUDA") == "1"
FRAME_DIGEST = "aaaa0aec087541e1c017b8fa76e0f7d3721b1a1a6e6dba752859a49f3d62bb24"
compute_lock = asyncio.Lock()
guest_lock = asyncio.Lock()


def channel_for(device):
    return "tpu" if device.startswith("tpu-") else "gpu"


async def cuda_ready():
    if not CUDA_ENABLED or not (RUN / "cuda.sock").is_socket():
        return False
    try:
        status = await request_socket(RUN / "cuda.sock", {"op": "status"}, 0.5)
        return status.get("ok") is True
    except (OSError, EOFError, ValueError):
        return False


def check_fault(device):
    if device == "kcs":
        return
    name = channel_for(device)
    sensor = STATE / "sensors" / (name + "_fault")
    if sensor.exists() and sensor.read_text().strip() == "1":
        raise RuntimeError(name + " fault asserted")


async def compute(args):
    if compute_lock.locked():
        raise RuntimeError("compute worker busy")
    async with compute_lock:
        start = time.monotonic()
        check_fault(args["device"])
        if args["device"] in ("graphics", "kcs"):
            raise ValueError(args["device"] + " requires a running guest")
        if args["compare_cuda"] and not await cuda_ready():
            raise RuntimeError("CUDA worker unavailable")
        # Pallas interpreter state is process-global. Retire it after every job.
        process = await asyncio.create_subprocess_exec(
            sys.executable, "kernels.py", args["device"], str(args["seed"]),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            raw, error = await asyncio.wait_for(process.communicate(), 40)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode:
            raise RuntimeError(error.decode(errors="replace")[-512:] or "Pallas job failed")
        result = json.loads(raw)
        result["compare_cuda"] = args["compare_cuda"]
        if args["compare_cuda"]:
            cuda = await request_socket(RUN / "cuda.sock", dict(args, op="compare"), 25)
            if not cuda["ok"]:
                raise RuntimeError(cuda.get("error", "CUDA comparison failed"))
            if cuda["result_sha256"] != result["result_sha256"]:
                raise RuntimeError("CPU interpreter and GPU kernel results differ")
            result["cuda"] = cuda
        check_fault(args["device"])
        result["elapsed_ms"] = elapsed(start)
        return result


class Channel:
    def __init__(self, name):
        self.name = name
        self.writer = None
        self.arch = None
        self.last_hello = 0
        self.pending = None
        self.future = None
        self.result = None

    def ready(self):
        return bool(self.writer and self.arch and time.monotonic() - self.last_hello < 20)

    async def connect(self):
        while True:
            try:
                reader, self.writer = await asyncio.open_unix_connection(
                    RUN / (self.name + ".sock"), limit=LIMIT)
                while True:
                    await self.message(await read(reader))
            except (EOFError, OSError, KeyError, TypeError, ValueError):
                pass
            finally:
                if self.writer:
                    self.writer.close()
                self.writer = self.arch = None
                if self.future and not self.future.done():
                    self.future.set_exception(ConnectionError("guest disconnected"))
            await asyncio.sleep(1)

    async def run(self, args):
        if not self.ready():
            raise RuntimeError(self.name + " guest agent offline")
        if guest_lock.locked():
            raise RuntimeError("guest busy")
        async with guest_lock:
            self.pending = dict(args, id=secrets.token_hex(12))
            self.future = asyncio.get_running_loop().create_future()
            try:
                self.writer.write(encode(dict(self.pending, op="run")))
                await self.writer.drain()
                return await asyncio.wait_for(self.future, 85)
            finally:
                self.pending = self.future = self.result = None

    async def message(self, message):
        op = message["op"]
        if op == "hello":
            arch = message.get("arch")
            if arch in ("aarch64", "x86_64"):
                self.arch, self.last_hello = arch, time.monotonic()
            return
        ident = message["id"]
        if not isinstance(ident, str) or len(ident) > 64:
            raise ValueError("invalid job id")
        ours = self.pending is not None and ident == self.pending["id"]
        if op == "submit":
            try:
                args = job(message)
                if channel_for(args["device"]) != self.name:
                    raise ValueError("wrong serial port")
                if ours and dict(args, id=ident) != self.pending:
                    raise ValueError("job does not match control request")
                if args["compare_cuda"] and not ours:
                    raise ValueError("CUDA comparison requires an operator request")
                result = await compute(args)
            except Exception as exc:
                result = {"ok": False, "error": str(exc) or type(exc).__name__}
            self.writer.write(encode(dict(result, op="result", id=ident)))
            await self.writer.drain()
            if ours:
                result.pop("values", None)
                self.result = result
        elif op == "done" and ours and not self.future.done():
            try:
                device = self.pending["device"]
                check_fault(device)
                if message.get("ok") is not True or message.get("guest_verified") is not True:
                    raise RuntimeError(str(message.get("error", "guest verification failed"))[:256])
                if device == "graphics":
                    result = {"ok": True, "device": device, "backend": "virtio-gpu-drm",
                              "shape": [64, 64], "result_sha256": FRAME_DIGEST}
                elif device == "kcs":
                    digest = message["result_sha256"]
                    if not isinstance(digest, str) or len(bytes.fromhex(digest)) != 32:
                        raise ValueError("invalid Get Device ID digest")
                    if message.get("ipmi_version") != "2.0":
                        raise RuntimeError("expected IPMI 2.0 Get Device ID response")
                    result = {"ok": True, "device": device, "backend": "linux-ipmi",
                              "ipmi_version": "2.0", "result_sha256": digest}
                    for key, bits in (("device_id", 8), ("product_id", 16), ("manufacturer_id", 24)):
                        if type(message[key]) is not int or not 0 <= message[key] < 1 << bits:
                            raise ValueError("invalid Get Device ID field")
                        result[key] = message[key]
                elif self.result and self.result["ok"]:
                    result = self.result
                else:
                    raise RuntimeError("missing compute result")
                if result["result_sha256"] != message.get("result_sha256"):
                    raise RuntimeError("guest digest mismatch")
                self.future.set_result(dict(result, guest_verified=True, guest_arch=self.arch))
            except Exception as exc:
                self.future.set_exception(exc)


channels = {name: Channel(name) for name in ("gpu", "tpu")}


async def handle(request):
    op = request.get("op")
    if op == "status":
        return {"ok": True, "busy": compute_lock.locked() or guest_lock.locked(),
                "cuda": await cuda_ready(),
                "guest": {name: ch.ready() for name, ch in channels.items()}}
    if op not in ("selftest", "guest"):
        raise ValueError("expected status, guest or selftest")
    args = job(request)
    start = time.monotonic()
    check_fault(args["device"])
    if op == "selftest":
        result = await compute(args)
        result.pop("values", None)
    else:
        result = await channels[channel_for(args["device"])].run(args)
    result["elapsed_ms"] = elapsed(start)
    return result


async def main():
    async with asyncio.TaskGroup() as group:
        for channel in channels.values():
            group.create_task(channel.connect())
        group.create_task(serve("workload.sock", handle))


if __name__ == "__main__":
    asyncio.run(main())
