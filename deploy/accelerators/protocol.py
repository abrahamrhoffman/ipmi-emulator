"""Bounded, newline-delimited JSON control messages on local sockets."""

import asyncio
import json
import os
from pathlib import Path
import time

STATE = Path(os.environ.get("IPMILAB_STATE", "/state"))
RUN = STATE / "run"
DEVICES = ("gpu-add", "gpu-matmul", "tpu-matmul", "graphics", "kcs")
ALIASES = {"gpu": "gpu-matmul", "tpu": "tpu-matmul"}
LIMIT = 32768


def job(request):
    device = request["device"]
    device = ALIASES.get(device, device)
    if device not in DEVICES:
        raise ValueError("unsupported accelerator job")
    seed = request.get("seed", 1)
    if type(seed) is not int or not 0 <= seed <= 255:
        raise ValueError("seed must be an integer between 0 and 255")
    compare = request.get("compare_cuda", False)
    if type(compare) is not bool or (compare and not device.startswith("gpu-")):
        raise ValueError("compare_cuda is valid only for GPU jobs")
    return {"device": device, "seed": seed, "compare_cuda": compare}


def elapsed(start):
    return round((time.monotonic() - start) * 1000, 2)


def encode(data):
    return json.dumps(data, separators=(",", ":"), allow_nan=False).encode() + b"\n"


async def read(reader):
    line = await reader.readline()
    if not line:
        raise EOFError("peer disconnected")
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


async def request_socket(path, request, timeout=45):
    async with asyncio.timeout(timeout):
        reader, writer = await asyncio.open_unix_connection(path, limit=LIMIT)
        try:
            writer.write(encode(request))
            await writer.drain()
            return await read(reader)
        finally:
            writer.close()


async def serve(name, handler):
    async def handle(reader, writer):
        try:
            async with asyncio.timeout(100):
                request = await asyncio.wait_for(read(reader), 5)
                response = await handler(request)
        except Exception as exc:
            response = {"ok": False, "error": str(exc) or type(exc).__name__}
        try:
            writer.write(encode(response))
            await writer.drain()
        finally:
            writer.close()

    os.umask(0o077)
    RUN.mkdir(exist_ok=True, parents=True)
    path = RUN / name
    if path.is_socket():
        path.unlink()
    server = await asyncio.start_unix_server(handle, path, limit=LIMIT)
    async with server:
        await server.serve_forever()
