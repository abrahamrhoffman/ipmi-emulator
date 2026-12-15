"""Local fixed-kernel CUDA comparison worker, isolated from guest traffic."""

import asyncio
import hashlib
import time

from protocol import elapsed, job, serve

lock = asyncio.Lock()


async def run(request):
    if request.get("op") == "status":
        return {"ok": True, "busy": lock.locked()}
    args = job(request)
    if request.get("op") != "compare" or not args["device"].startswith("gpu-"):
        raise ValueError("only GPU comparison jobs are supported")
    if lock.locked():
        raise RuntimeError("CUDA worker busy")
    async with lock:
        start = time.monotonic()
        process = await asyncio.create_subprocess_exec(
            "/app/compare", args["device"], str(args["seed"]),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            raw, error = await asyncio.wait_for(process.communicate(), 20)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode or len(raw) != 8192:
            raise RuntimeError(error.decode(errors="replace")[:256] or "CUDA job failed")
        return {"ok": True, "device": args["device"], "backend": "cuda-sm121",
                "result_sha256": hashlib.sha256(raw).hexdigest(), "elapsed_ms": elapsed(start)}


if __name__ == "__main__":
    asyncio.run(serve("cuda.sock", run))
