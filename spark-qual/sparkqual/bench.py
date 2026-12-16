"""Local vLLM chat benchmark, usable as a standalone worker module.

Warmups and exact-answer checks are outside the throughput window. A request's
TTFT runs from POST to its first nonempty content delta. TPOT approximates
inter-token latency as (last - first content arrival) / (completion_tokens - 1).
A delta can carry multiple tokens, so TPOT is a per-request average, not an
individual token trace. Quantiles summarize requests, with nearest-rank p99.
Throughput uses the server's reported token counts and one wall-clock window.
"""

import http.client
import json
import math
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlsplit


class BenchmarkError(RuntimeError):
    """The server or stream did not provide a trustworthy measurement."""


def _validate(w):
    def text(value):
        return isinstance(value, str) and bool(value.strip())

    if not text(w.get("model")):
        raise ValueError("model must be the served model name")
    for key, minimum in (("requests", 1), ("concurrency", 1), ("warmup", 0),
                         ("max_tokens", 2), ("check_tokens", 1), ("seed", 0)):
        if type(w.get(key)) is not int or w[key] < minimum:
            raise ValueError(f"{key} must be an integer >= {minimum}")
    timeout = w.get("timeout_s")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout_s must be finite and positive")
    prompts = w.get("prompts")
    if not isinstance(prompts, list) or not prompts or not all(map(text, prompts)):
        raise ValueError("prompts must be a nonempty list of nonempty strings")
    checks = w.get("checks")
    if not isinstance(checks, list) or not checks:
        raise ValueError("at least one exact-answer check is required")
    for case in checks:
        if not isinstance(case, dict) or not all(text(case.get(k)) for k in ("prompt", "expected")):
            raise ValueError("each check needs nonempty prompt and expected strings")
    if not isinstance(w.get("chat_template_kwargs", {}), dict):
        raise ValueError("chat_template_kwargs must be a mapping")


def _read_stream(response, start, timeout, limit, fixed):
    """Parse vLLM's single-choice, one-JSON-object-per-data-line SSE dialect."""
    if response.status != 200:
        raise BenchmarkError(f"chat endpoint returned HTTP {response.status}")
    if response.headers.get_content_type() != "text/event-stream":
        raise BenchmarkError("chat endpoint did not return text/event-stream")
    pieces = []
    first = last = finish = tokens = None
    while True:
        raw = response.readline(1024 * 1024 + 1)
        received = time.perf_counter()
        if received - start > timeout:
            raise BenchmarkError("chat completion exceeded timeout_s")
        if not raw:
            raise BenchmarkError("incomplete stream, missing [DONE]")
        if len(raw) > 1024 * 1024:
            raise BenchmarkError("oversized stream event")
        line = raw.strip()
        if not line or line.startswith(b":"):
            continue
        if not line.startswith(b"data:"):
            raise BenchmarkError("invalid SSE data line")
        data = line[5:].strip()
        if data == b"[DONE]":
            break
        try:
            event = json.loads(data)
        except (ValueError, UnicodeError) as exc:
            raise BenchmarkError("invalid JSON in chat stream") from exc
        if not isinstance(event, dict) or "error" in event:
            raise BenchmarkError("chat stream reported an error")
        choices = event.get("choices")
        if not isinstance(choices, list) or len(choices) > 1:
            raise BenchmarkError("expected a single-choice chat stream")
        if choices:
            c = choices[0]
            if finish is not None or not isinstance(c, dict) or c.get("index", 0) != 0:
                raise BenchmarkError("unexpected chat choice")
            delta = c.get("delta", {})
            if not isinstance(delta, dict):
                raise BenchmarkError("invalid chat delta")
            content = delta.get("content")
            if content is not None and not isinstance(content, str):
                raise BenchmarkError("non-text chat content")
            if content:
                if first is None:
                    first = received
                last = received
                pieces.append(content)
            finish = c.get("finish_reason")
            if finish not in (None, "stop", "length"):
                raise BenchmarkError("unexpected finish reason")
        usage = event.get("usage")
        if usage is not None:
            if finish is None or tokens is not None or not isinstance(usage, dict):
                raise BenchmarkError("expected exactly one final usage record")
            tokens = usage.get("completion_tokens")
            if type(tokens) is not int or not 1 <= tokens <= limit:
                raise BenchmarkError("invalid completion_tokens")
    if finish is None or first is None or tokens is None:
        raise BenchmarkError("missing finish reason, content, or final usage")
    if fixed and (tokens != limit or finish != "length"):
        raise BenchmarkError("fixed-length generation ended unexpectedly")
    if fixed and last <= first:
        raise BenchmarkError("need at least two content arrivals to measure TPOT")
    timing = {
        "completion_tokens": tokens,
        "ttft_ms": (first - start) * 1000,
        "tpot_ms": (last - first) * 1000 / (tokens - 1) if tokens > 1 else None,
        "elapsed_ms": (received - start) * 1000,
    }
    return "".join(pieces).strip(), finish, timing


def _chat(url, workload, prompt, fixed):
    limit = workload["max_tokens" if fixed else "check_tokens"]
    body = {
        "model": workload["model"],
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": limit,
        "temperature": 0,
        "seed": workload["seed"],
        "stream": True,
        "stream_options": {"include_usage": True},
        "ignore_eos": fixed,
        # Preserve special tokens for timing even when decoding past EOS.
        "skip_special_tokens": not fixed,
    }
    if "chat_template_kwargs" in workload:
        body["chat_template_kwargs"] = workload["chat_template_kwargs"]
    encoded = json.dumps(body, allow_nan=False).encode()
    timeout = workload["timeout_s"]
    connection = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = connection(url.hostname, url.port, timeout=timeout)
    try:
        start = time.perf_counter()
        conn.request("POST", url.path.rstrip("/") + "/chat/completions", encoded,
                     {"Content-Type": "application/json", "Accept": "text/event-stream"})
        with conn.getresponse() as response:
            return _read_stream(response, start, timeout, limit, fixed)
    except (OSError, http.client.HTTPException) as exc:
        raise BenchmarkError(f"chat transport failure: {exc}") from exc
    finally:
        conn.close()


def run_benchmark(base_url: str, workload: dict) -> dict:
    """Exercise a running OpenAI-compatible vLLM endpoint (URL ends in /v1).

    A wrong answer returns correct=False. Transport failures, partial streams,
    malformed usage and unmeasurable generation fail the whole run.
    """
    url = urlsplit(base_url)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.query or url.fragment):
        raise ValueError("base_url must be an HTTP(S) URL without credentials, query or fragment")
    w = {"seed": 0, "warmup": 1, "timeout_s": 120, "check_tokens": 32, **workload}
    _validate(w)

    def generate(i):
        idx = i % len(w["prompts"])
        _, _, timing = _chat(url, w, w["prompts"][idx], fixed=True)
        return {"index": i, "prompt_index": idx, **timing}

    checks = []
    for i, case in enumerate(w["checks"]):
        actual, finish, _ = _chat(url, w, case["prompt"], fixed=False)
        expected = case["expected"].strip()
        checks.append({"index": i, "actual": actual, "expected": expected, "finish_reason": finish,
                       "passed": finish == "stop" and actual == expected})

    for i in range(w["warmup"]):
        generate(i)

    count = w["requests"]
    samples = [None] * count
    pool = ThreadPoolExecutor(max_workers=min(count, w["concurrency"]))
    try:
        start = time.perf_counter()
        jobs = [pool.submit(generate, i) for i in range(count)]
        for job in as_completed(jobs):
            result = job.result()
            samples[result["index"]] = result
        elapsed = time.perf_counter() - start
    finally:
        pool.shutdown(wait=True, cancel_futures=True)

    total = sum(s["completion_tokens"] for s in samples)
    report = {
        "correct": all(c["passed"] for c in checks),
        "checks": checks,
        "samples": samples,
        "output_tokens": total,
        "duration_s": elapsed,
        "tokens_s": total / elapsed,
    }
    for metric in ("ttft", "tpot"):
        values = sorted(s[metric + "_ms"] for s in samples)
        report[metric + "_ms"] = statistics.median(values)
        report[metric + "_p99_ms"] = values[math.ceil(0.99 * count) - 1]
    return report
