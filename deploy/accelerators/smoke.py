#!/usr/bin/env python3
"""Test local Docker images with private stand-ins for QEMU's serial sockets."""

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time

import guest


def connect(path, data):
    client = socket.socket(socket.AF_UNIX)
    client.settimeout(95)
    client.connect(str(path))
    client.sendall(guest.encode(data))
    return client


def receive(conn):
    return json.loads(conn.makefile("rb").readline(guest.LIMIT))


def start(stack, state, image, *extra):
    cmd = ["docker", "run", "--rm", "--detach", "--network=none", "--cap-drop=ALL",
           "--security-opt=no-new-privileges", "-v", str(state) + ":/state",
           *extra, image]
    ident = subprocess.check_output(cmd, text=True).strip()
    stack.callback(subprocess.run, ["docker", "rm", "-f", ident], stdout=subprocess.DEVNULL)


def live(sock, cuda):
    """Use an existing deployed guest. Never change guest state or fault flags."""
    with connect(sock, {"op": "status"}) as conn:
        status = receive(conn)
    if not all(status["guest"].values()):
        raise RuntimeError("both guest serial channels must be online")
    for device in ("kcs", "graphics", "gpu-add", "gpu-matmul", "tpu-matmul"):
        data = {"op": "guest", "device": device, "seed": 7,
                "compare_cuda": cuda and device.startswith("gpu-")}
        with connect(sock, data) as conn:
            result = receive(conn)
        print(json.dumps(result), flush=True)
        assert result["ok"] and result["guest_verified"], result
        if data["compare_cuda"]:
            assert result["cuda"]["result_sha256"] == result["result_sha256"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cuda", action="store_true")
    parser.add_argument("--guest-socket", type=Path,
                        help="test a running guest via the specified workload.sock")
    args = parser.parse_args()
    if args.guest_socket:
        live(args.guest_socket, args.cuda)
        return
    with ExitStack() as stack:
        state = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        run = state / "run"
        run.mkdir()
        (state / "sensors").mkdir()
        sock = run / "workload.sock"

        def query(**data):
            with connect(sock, data) as conn:
                result = receive(conn)
            print(data, result, flush=True)
            return result

        listeners = {}
        for name in ("gpu", "tpu"):
            listener = stack.enter_context(socket.socket(socket.AF_UNIX))
            listener.settimeout(15)
            listener.bind(str(run / (name + ".sock")))
            listener.listen()
            listeners[name] = listener

        if args.cuda:
            start(stack, state, "ipmilab-cuda:local", "--device=nvidia.com/gpu=0")
        start(stack, state, "ipmilab-accel:local", "-e", "IPMILAB_CUDA=1")
        ports = {}
        for name, listener in listeners.items():
            conn, _ = listener.accept()
            stack.enter_context(conn)
            conn.setblocking(False)
            port = object.__new__(guest.Port)
            port.fd, port.buf = conn.fileno(), b""
            port.send({"op": "hello", "arch": os.uname().machine})
            ports[name] = port
        time.sleep(0.2)
        status = query(op="status")
        assert all(status["guest"].values()) and status["cuda"] == args.cuda
        for device in ("gpu-add", "gpu-matmul", "tpu-matmul"):
            direct = query(op="selftest", device=device, seed=7,
                           compare_cuda=args.cuda and device.startswith("gpu-"))
            assert direct["ok"]
            name = device[:3]
            port = ports[name]
            port.send({"op": "hello", "arch": os.uname().machine})
            with connect(sock, dict(op="guest", device=device, seed=7)) as req:
                command = port.read(5)
                assert command["op"] == "run"
                assert guest.perform(port, command)["ok"]
                result = receive(req)
                assert result["guest_verified"] and result["result_sha256"] == direct["result_sha256"]
                print("Guest protocol", device, "verified", flush=True)
            fault = state / "sensors" / (name + "_fault")
            fault.write_text("1\n")
            assert "fault" in query(op="selftest", device=device)["error"]
            fault.unlink()
        assert not query(op="selftest", device="graphics")["ok"]
        assert not query(op="selftest", device="tpu", compare_cuda=True)["ok"]
        assert not query(op="selftest", device="gpu", seed=-1)["ok"]
        assert not query(op="unknown")["ok"]
        assert not query(op="selftest", device="gpunonsense")["ok"]
        assert hashlib.sha256(guest.triangle()).hexdigest() == (
            "aaaa0aec087541e1c017b8fa76e0f7d3721b1a1a6e6dba752859a49f3d62bb24")
        ports["gpu"].send({"op": "hello", "arch": os.uname().machine})
        result = guest.perform(ports["gpu"], {"device": "gpu-add", "seed": 255, "id": "direct"})
        assert result["guest_verified"]
        print("Guest-initiated job verified")


if __name__ == "__main__":
    main()
