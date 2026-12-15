"""Functional GPU/TPU interpreters. Invoked in a separate process per job."""

import base64
import hashlib
import json
import sys
import time

import jax
from jax import pallas as pl
import jax.numpy as jnp
import numpy as np

from protocol import elapsed, job


def interpret(device, seed):
    start = time.monotonic()
    shape = (16, 128)
    left = ((np.arange(16 * 128) + seed) % 7 - 3).reshape(shape).astype(np.float32)
    add = device == "gpu-add"
    right_shape = shape if add else (128, 128)
    right = ((np.arange(np.prod(right_shape)) * 3 + seed) % 11 - 5).reshape(right_shape).astype(np.float32)
    reference = left + right if add else left @ right
    if device.startswith("gpu-"):
        from jax.pallas import mosaic_gpu as gpu
        params = gpu.InterpretGPUParams()
        backend = "pallas-gpu-cpu"
    elif device == "tpu-matmul":
        from jax.pallas import tpu
        params = tpu.InterpretParams()
        backend = "pallas-tpu-cpu"
    else:
        raise ValueError("expected gpu-add, gpu-matmul or tpu-matmul")

    def kernel(a, b, out):
        out[...] = a[...] + b[...] if add else jnp.dot(a[...], b[...])

    run = pl.pallas_call(kernel, out_shape=jax.ShapeDtypeStruct(shape, jnp.float32),
                         interpret=params)
    result = np.asarray(run(jnp.asarray(left), jnp.asarray(right)))
    np.testing.assert_array_equal(result, reference)
    raw = result.astype("<i4").tobytes()
    return {"ok": True, "device": device, "seed": seed, "backend": backend,
            "shape": shape, "result_sha256": hashlib.sha256(raw).hexdigest(),
            "values": base64.b64encode(raw).decode(), "kernel_ms": elapsed(start)}


if __name__ == "__main__":
    args = job({"device": sys.argv[1], "seed": int(sys.argv[2])})
    print(json.dumps(interpret(args["device"], args["seed"])))
