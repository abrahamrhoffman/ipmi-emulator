#!/usr/bin/python3
"""Guest-side CLI and systemd agent. No packages or network access required."""

import argparse
import base64
import ctypes
import fcntl
import hashlib
import json
import mmap
import os
from pathlib import Path
import secrets
import select
import socket
import struct
import time

SOCKET = "/run/ipmilab/guest.sock"
DEVICES = ("gpu-add", "gpu-matmul", "tpu-matmul", "graphics")
LIMIT = 32768


def kcs_identity():
    """Issue Get Device ID over the guest Linux IPMI system interface."""
    # Linux UAPI ipmi.h on LP64. Keep the buffers alive while ioctl follows
    # their pointers. The system interface is channel 0xf at LUN 0.
    addr = ctypes.create_string_buffer(40)
    struct.pack_into("@ihB", addr, 0, 0x0C, 0x0F, 0)
    data = ctypes.create_string_buffer(272)
    request = struct.pack("@PIlBBHP", ctypes.addressof(addr), 8, 1, 6, 1, 0, 0)
    response = struct.pack("@iPIlBBHP", 0, ctypes.addressof(addr), len(addr), 0,
                           0, 0, len(data), ctypes.addressof(data))
    with open("/dev/ipmi0", "r+b", buffering=0) as fd:
        fcntl.ioctl(fd, 0x8028690D, request)  # IPMICTL_SEND_COMMAND
        if not select.select([fd], [], [], 8)[0]:
            raise TimeoutError("Get Device ID timed out")
        received = fcntl.ioctl(fd, 0xC030690C, response)  # IPMICTL_RECEIVE_MSG
    kind, _, _, seq, netfn, cmd, length, _ = struct.unpack("@iPIlBBHP", received)
    raw = data.raw[:length]
    if (kind, seq, netfn, cmd) != (1, 1, 7, 1) or len(raw) < 12 or raw[0]:
        raise RuntimeError("unexpected Get Device ID response")
    return {"ok": True, "device": "kcs", "backend": "linux-ipmi", "device_id": raw[1],
            "result_sha256": hashlib.sha256(raw).hexdigest(),
            "ipmi_version": f"{raw[5] & 15}.{raw[5] >> 4}",
            "manufacturer_id": int.from_bytes(raw[7:10], "little"),
            "product_id": int.from_bytes(raw[10:12], "little")}


def triangle():
    """Return a 64x64 XRGB8888 test pattern, with the triangle centered."""
    return b"".join(
        b"\x40\xbd\x16\xff" if 8 <= y < 56 and abs(x - 32) * 2 <= y - 8
        else b"\x31\x18\x0b\xff"
        for y in range(64) for x in range(64)
    )


def render():
    # Use the virtio-gpu DRM driver's offscreen dumb buffer. This exercises
    # guest device I/O and software rasterization, independent of a display.
    for card in sorted(Path("/sys/class/drm").glob("card[0-9]*")):
        if not card.name[4:].isdigit():
            continue
        # DRM may publish the virtio device or its parent PCI transport.
        device = card / "device"
        drivers = [device / "driver", *device.glob("virtio*/driver")]
        if any(driver.resolve().name == "virtio_gpu" for driver in drivers):
            path = Path("/dev/dri") / card.name
            break
    else:
        raise RuntimeError("virtio_gpu DRM device unavailable")
    pattern = triangle()
    with path.open("r+b", buffering=0) as fd:
        # Linux drm_mode.h DRM_IOCTL_MODE_{CREATE,MAP,DESTROY}_DUMB.
        create = struct.pack("6IQ", 64, 64, 32, 0, 0, 0, 0)
        handle, pitch, size = struct.unpack("6IQ", fcntl.ioctl(fd, 0xC02064B2, create))[4:]
        try:
            mapping = fcntl.ioctl(fd, 0xC01064B3, struct.pack("IIQ", handle, 0, 0))
            offset = struct.unpack("IIQ", mapping)[2]
            with mmap.mmap(fd.fileno(), size, offset=offset) as buf:
                for row in range(64):
                    buf[row*pitch:row*pitch+256] = pattern[row*256:(row+1)*256]
                result = b"".join(buf[y*pitch:y*pitch+256] for y in range(64))
            if result != pattern:
                raise RuntimeError("virtio-gpu framebuffer readback failed")
        finally:
            fcntl.ioctl(fd, 0xC00464B4, struct.pack("I", handle))
    return {"ok": True, "device": "graphics", "backend": "virtio-gpu-drm",
            "shape": [64, 64], "card": str(path), "result_sha256": hashlib.sha256(result).hexdigest()}


def verify(reply, request):
    """Independently calculate the output and compare all 2,048 elements."""
    device, seed = request["device"], request["seed"]
    if reply["device"] != device or reply["seed"] != seed:
        raise ValueError("workload mismatch")
    raw = base64.b64decode(reply.pop("values"), validate=True)
    if len(raw) != 8192 or hashlib.sha256(raw).hexdigest() != reply["result_sha256"]:
        raise ValueError("bad response checksum")
    a = [(i + seed) % 7 - 3 for i in range(16 * 128)]
    b = [(i * 3 + seed) % 11 - 5 for i in range(128 * 128)]
    if device == "gpu-add":
        expected = [x + y for x, y in zip(a, b)]
    else:
        expected = [sum(a[r*128+k] * b[k*128+c] for k in range(128))
                    for r in range(16) for c in range(128)]
    if struct.pack("<2048i", *expected) != raw:
        raise ValueError("guest reference mismatch")


def encode(data):
    return json.dumps(data, separators=(",", ":")).encode() + b"\n"


class Port:
    def __init__(self, name):
        path = Path("/dev/virtio-ports") / ("org.ipmilab." + name)
        if not path.exists():
            for port in Path("/sys/class/virtio-ports").glob("*/name"):
                if port.read_text().strip() == path.name:
                    path = Path("/dev") / port.parent.name
                    break
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        self.buf = b""

    def send(self, data):
        raw = encode(data)
        while raw:
            if not select.select([], [self.fd], [], 5)[1]:
                raise TimeoutError("serial write timeout")
            raw = raw[os.write(self.fd, raw):]

    def read(self, timeout):
        deadline = time.monotonic() + timeout
        while b"\n" not in self.buf:
            if not select.select([self.fd], [], [], max(0, deadline - time.monotonic()))[0]:
                raise TimeoutError("serial read timeout")
            more = os.read(self.fd, LIMIT)
            if not more:
                raise EOFError("serial port disconnected")
            self.buf += more
            if len(self.buf) > LIMIT:
                raise ValueError("serial message too long")
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)


def perform(port, request):
    started = time.monotonic()
    ident = request["id"]
    try:
        if request["device"] == "graphics":
            result = render()
        elif request["device"] == "kcs":
            result = kcs_identity()
        else:
            port.send(dict(request, op="submit"))
            result = port.read(75)
            if result.pop("id") != ident or result.pop("op") != "result":
                raise ValueError("unexpected serial response")
            if result["ok"]:
                verify(result, request)
        result["guest_verified"] = result["ok"]
    except Exception as exc:
        result = {"ok": False, "error": str(exc), "device": request["device"]}
    result["guest_ms"] = round((time.monotonic() - started) * 1000, 2)
    port.send(dict(result, op="done", id=ident))
    return result


def serve():
    ports = {name: Port(name) for name in ("gpu", "tpu")}
    by_fd = {port.fd: port for port in ports.values()}
    Path(SOCKET).unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(SOCKET)
        server.listen(1)
        last_hello = 0
        while True:
            if time.monotonic() - last_hello > 4:
                for port in ports.values():
                    port.send({"op": "hello", "arch": os.uname().machine})
                last_hello = time.monotonic()
            ready, _, _ = select.select([*by_fd, server], [], [], 1)
            for fd in ready:
                if fd == server:
                    conn, _ = server.accept()
                    with conn:
                        conn.settimeout(3)
                        try:
                            req = json.loads(conn.makefile("rb").readline(1024))
                            if req["device"] not in DEVICES:
                                raise ValueError("unsupported workload")
                            req["id"] = secrets.token_hex(8)
                            name = "tpu" if req["device"] == "tpu-matmul" else "gpu"
                            response = perform(ports[name], req)
                            conn.sendall(encode(response))
                        except (OSError, ValueError, KeyError):
                            continue
                else:
                    port = by_fd[fd]
                    req = port.read(5)
                    if req.get("op") == "run":
                        perform(port, req)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("device", choices=(*DEVICES, "serve", "kcs"))
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    if args.device == "serve":
        serve()
        return
    if args.device == "kcs":
        print(json.dumps(kcs_identity()))
        return
    if not 0 <= args.seed <= 255:
        parser.error("--seed must be between 0 and 255")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(85)
        conn.connect(SOCKET)
        conn.sendall(encode(vars(args)))
        reply = json.loads(conn.makefile("rb").readline(LIMIT))
    print(json.dumps(reply, indent=2))
    raise SystemExit(0 if reply["ok"] else 1)


if __name__ == "__main__":
    main()
