"""No weights or GPU are needed to exercise the vLLM streaming client."""

import http.server
import json
import threading
import time
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from sparkqual.bench import BenchmarkError, run_benchmark


WORKLOAD = {
    "model": "test",
    "prompts": ["prompt-0", "prompt-1"],
    "checks": [{"prompt": "two plus two", "expected": "4"}],
    "max_tokens": 4,
    "requests": 6,
    "concurrency": 2,
    "warmup": 1,
    "timeout_s": 3,
    "seed": 17,
    "chat_template_kwargs": {"enable_thinking": False},
}


def choice(text, finish=None):
    return {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish}]}


def stream(body, problem, answer):
    fixed = body["ignore_eos"]
    count = body["max_tokens"] if fixed else 1
    events = [
        {"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]},
        choice("a" if fixed else answer),
        choice("b" if fixed else "", "length" if fixed else "stop"),
        {"choices": [], "usage": {"completion_tokens": count}},
        "[DONE]",
    ]
    if fixed:
        if problem == "missing usage":
            del events[-2]
        elif problem == "missing done":
            events.pop()
        elif problem == "missing finish":
            events[2] = choice("b")
        elif problem == "short":
            events[3]["usage"]["completion_tokens"] = count - 1
        elif problem == "invalid usage":
            events[3]["usage"]["completion_tokens"] = True
        elif problem == "duplicate usage":
            events.insert(4, events[3])
        elif problem == "error":
            events[2] = {"error": {"message": "down"}}
        elif problem == "bad json":
            events[2] = "..."
        elif problem == "one chunk":
            events[1] = choice("")
        elif problem == "unexpected end":
            events[2] = choice("b", "stop")
    elif problem == "check truncated":
        events[2] = choice("", "length")
    return events


@contextmanager
def endpoint(problem=None, answer=" 4 "):
    calls = []
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with lock:
                calls.append((self.path, body))
                self.server.live += 1
                self.server.peak = max(self.server.peak, self.server.live)
            try:
                self.send_response(503 if problem == "unavailable" else 200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.end_headers()
                self.wfile.write(b": heartbeat\r\n\r\n")
                for i, item in enumerate(stream(body, problem, answer)):
                    if i == 2 and not problem:
                        time.sleep(0.012)
                    if item == "[DONE]":
                        with lock:
                            self.server.live -= 1
                    msg = item if isinstance(item, str) else json.dumps(item)
                    self.wfile.write(f"data: {msg}\r\n\r\n".encode())
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.live = server.peak = 0
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1/", calls, server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class StreamingTest(unittest.TestCase):
    def test_real_stream_with_bounded_concurrency(self):
        with endpoint() as (base, calls, server):
            run = run_benchmark(base, WORKLOAD)
        self.assertTrue(run["correct"])
        self.assertEqual(run["checks"][0]["actual"], "4")
        self.assertEqual(server.peak, 2)
        self.assertEqual(len(calls), 8)
        for i, (route, body) in enumerate(calls):
            self.assertEqual(route, "/v1/chat/completions")
            self.assertEqual(body["seed"], 17)
            self.assertEqual(body["temperature"], 0)
            self.assertTrue(body["stream"])
            self.assertEqual(body["stream_options"], {"include_usage": True})
            self.assertEqual(body["ignore_eos"], i > 0)
            self.assertEqual(body["max_tokens"], 4 if i else 32)
            self.assertFalse(body["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual([s["prompt_index"] for s in run["samples"]], [0, 1, 0, 1, 0, 1])
        self.assertEqual(run["output_tokens"], 24)
        self.assertAlmostEqual(run["tokens_s"], 24 / run["duration_s"])
        for metric in ("ttft", "tpot"):
            self.assertGreater(run[metric + "_ms"], 0)
            self.assertEqual(run[metric + "_p99_ms"], max(s[metric + "_ms"] for s in run["samples"]))
        json.dumps(run, allow_nan=False)

    def test_failed_exact_answer_and_truncated_check(self):
        for mode, answer in ((None, "four"), ("check truncated", "4")):
            with self.subTest(mode=mode), endpoint(mode, answer) as (base, _, _):
                run = run_benchmark(base, {**WORKLOAD, "requests": 1, "warmup": 0})
                self.assertFalse(run["correct"])
                self.assertEqual(run["checks"][0]["actual"], answer)
                self.assertEqual(len(run["samples"]), 1)

    def test_bad_stream_fails_closed(self):
        for mode in ("missing usage", "missing done", "missing finish", "short", "invalid usage",
                     "duplicate usage", "error", "bad json", "unavailable", "one chunk", "unexpected end"):
            with self.subTest(mode=mode), endpoint(mode) as (base, _, _):
                with self.assertRaises(BenchmarkError):
                    run_benchmark(base, WORKLOAD)

    def test_invalid_config_rejected_before_transport(self):
        for key, value in (("checks", []), ("checks", [{"prompt": "A", "expected": ""}]),
                           ("prompts", [""]), ("max_tokens", 1), ("concurrency", 0),
                           ("requests", True), ("timeout_s", float("nan")), ("warmup", -1)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                run_benchmark("http://localhost/v1", {**WORKLOAD, key: value})

    def test_tpot_uses_arrivals_not_chunk_count(self):
        from sparkqual.bench import _read_stream
        from unittest.mock import Mock
        response = Mock(status=200)
        response.headers.get_content_type.return_value = "text/event-stream"
        response.readline.side_effect = [
            b"data: " + (x if isinstance(x, str) else json.dumps(x)).encode() + b"\n"
            for x in stream({"ignore_eos": True, "max_tokens": 5}, None, "")
        ]
        with patch("sparkqual.bench.time.perf_counter", side_effect=[1, 2, 3, 4, 5]):
            _, _, timing = _read_stream(response, 0, 6, 5, True)
        self.assertEqual(timing["ttft_ms"], 2000)
        self.assertEqual(timing["tpot_ms"], 250)
        self.assertEqual(timing["elapsed_ms"], 5000)


if __name__ == "__main__":
    unittest.main()
