"""Run with python3 tests/bmc_smoke.py after building ipmilab-bmc:local.

The outer process starts a disposable, network-isolated container. Inside it
real ipmi_sim and ipmitool communicate over loopback. The socket fixtures
stand in for QEMU and the worker so neither a VM nor a host port is needed.
"""

from pathlib import Path
import os
import secrets
import socket
import socketserver
import subprocess
import threading
import time


def inside():
    state = Path("/state")
    password = state / "password"
    password.write_text(secrets.token_hex(10) + "\n")
    env = dict(os.environ, NODE_NAME="node-arm-01", IPMI_USER="operator",
               IPMI_GUID="841cafbc-a158-4e13-99b0-e60047c40011",
               IPMI_ADDRESS="192.0.2.14", IPMI_PASSWORD_FILE=str(password), IPMI_PORT="9624")
    (state / "run").mkdir()
    commands = []

    class Worker(socketserver.StreamRequestHandler):
        boot = "NONE ONCE UEFI"
        power = False

        def handle(self):
            line = self.rfile.readline(256).decode().strip()
            commands.append(line)
            if line == "GET POWER":
                result = f"OK {int(Worker.power)}"
            elif line == "GET BOOT":
                result = f"OK {Worker.boot}"
            elif line.startswith("SET POWER "):
                Worker.power = line.split()[-1] not in ("OFF", "SOFT")
                result = "OK"
            elif line.startswith("SET BOOT "):
                Worker.boot = line.removeprefix("SET BOOT ")
                result = "OK"
            else:
                result = "ERR unexpected request"
            self.wfile.write((result + "\n").encode())

    base = ["ipmitool", "-I", "lanplus", "-C", "3", "-U", env["IPMI_USER"],
            "-f", str(password), "-H", "127.0.0.1", "-p", env["IPMI_PORT"], "-N", "1", "-R", "1"]

    def ipmi(cmd, *, ok=True, extra=()):
        p = subprocess.run([*base, *extra, *cmd.split()], capture_output=True, text=True, timeout=6)
        assert (p.returncode == 0) == ok, (cmd, p.returncode, p.stdout, p.stderr)
        return p.stdout

    def launch():
        process = subprocess.Popen(["python3", "/usr/local/bin/bmc-config"], env=env)
        time.sleep(1.3)
        assert process.poll() is None
        return process

    def terminate(process):
        process.terminate()
        process.wait(timeout=4)

    def vm_query(netfn, cmd, data=b""):
        # IPMI VM codec framing as used by QEMU's ipmi-bmc-extern backend.
        with socket.create_connection(("127.0.0.1", 9002), timeout=3) as link:
            request = bytes([1, netfn << 2, cmd]) + data
            request += bytes([-sum(request) & 255])
            wire = bytearray()
            for b in request:
                if b in (0xa0, 0xa1, 0xaa):
                    wire.extend([0xaa, b | 0x10])
                else:
                    wire.append(b)
            link.sendall(wire + b"\xa0")
            reply = bytearray()
            while True:
                chunk = link.recv(1)
                assert chunk, "VM connection closed"
                if chunk == b"\xa0":
                    break
                if chunk == b"\xa1":
                    reply.clear()
                    continue
                if chunk == b"\xaa":
                    reply.append(link.recv(1)[0] & ~0x10)
                else:
                    reply.extend(chunk)
            assert reply[:4] == bytes([1, (netfn + 1) << 2, cmd, 0]), reply
            assert sum(reply) % 256 == 0
            return reply[4:-1]

    def sol_test(uart):
        with subprocess.Popen([*base, "sol", "activate"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as sol:
            try:
                time.sleep(0.4)
                uart.sendall(b"LAB-BOOT-MARKER\r\n")
                time.sleep(0.3)
                sol.stdin.write(b"console-test\r\n")
                sol.stdin.flush()
                uart.settimeout(3)
                received = b""
                while b"console-test" not in received:
                    chunk = uart.recv(128)
                    assert chunk
                    received += chunk
                output, _ = sol.communicate(b"~.\n", timeout=4)
                assert b"LAB-BOOT-MARKER" in output, output
            finally:
                if sol.poll() is None:
                    sol.kill()

    with socketserver.UnixStreamServer("/state/run/control.sock", Worker) as server, \
            socket.create_server(("127.0.0.1", 9003)) as listener:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        listener.settimeout(3)
        process = launch()
        try:
            uart, _ = listener.accept()
            with uart:
                assert "IPMI Version" in ipmi("mc info")
                assert env["IPMI_GUID"] in ipmi("mc guid")
                assert env["NODE_NAME"] in ipmi("fru print")
                lan = ipmi("lan print 1")
                assert env["IPMI_ADDRESS"] in lan and "XXXaXXXXXXXXXXX" in lan, lan
                assert "aes_cbc_128" in ipmi("channel getciphers ipmi 1")
                ipmi("mc info", ok=False, extra=["-C", "17"])
                ipmi("mc info", ok=False, extra=["-I", "lan"])
                ipmi("lan set 1 ipsrc dhcp", ok=False)
                assert "off" in ipmi("power status")
                for verb in ("on", "cycle", "reset", "soft", "off"):
                    ipmi("power " + verb)
                    assert commands[-1] == "SET POWER " + verb.upper(), commands
                    assert ("off" if verb in ("off", "soft") else "on") in ipmi("power status")
                ipmi("raw 0 8 3 8")
                ipmi("raw 0 8 5 0xe0 4 0 0 0")
                assert Worker.boot == "PXE PERSISTENT UEFI", Worker.boot
                assert ipmi("raw 0 9 5 0 0").split() == "01 05 e0 04 00 00 00".split()
                assert "Options apply to all future boots" in ipmi("chassis bootparam get 5")
                ipmi("chassis bootdev disk options=efiboot")
                assert Worker.boot == "DISK ONCE UEFI", Worker.boot
                ipmi("chassis bootdev pxe")
                assert Worker.boot == "PXE ONCE BIOS", Worker.boot
                # ipmitool 1.8.19 can exit zero after a bootdev error. Check raw completion.
                ipmi("raw 0 8 5 0x80 0x14 0 0 0", ok=False)
                assert Worker.boot == "PXE ONCE BIOS"
                assert vm_query(0x06, 0x01) == bytes.fromhex(ipmi("raw 6 1"))
                assert vm_query(0x00, 0x09, bytes([5, 0, 0])) == bytes.fromhex(ipmi("raw 0 9 5 0 0"))
                assert len(ipmi("sensor list").splitlines()) == 8
                gpu = state / "sensors" / "gpu"
                gpu.write_text("94\n")
                time.sleep(1.2)
                gpu_line = next(s for s in ipmi("sensor list").splitlines() if "GPU Temp" in s)
                assert "94.000" in gpu_line and "cr" in gpu_line, gpu_line
                gpu.write_text("41\n")
                time.sleep(1.2)
                events = ipmi("sel elist")
                assert "GPU Temp" in events and "Deasserted" in events and "Pre-Init" not in events, events
                sol_test(uart)
        finally:
            terminate(process)
        password.write_text(secrets.token_hex(8) + "\n")
        process = launch()
        try:
            assert "GPU Temp" in ipmi("sel elist")
            assert not list(state.rglob("users.mc*"))
        finally:
            terminate(process)
        server.shutdown()
    print("PASS LAN+, boot flags, power, VM codec, SOL, sensors, FRU, SEL persistence, key rotation")


if __name__ == "__main__":
    if os.getenv("IPMILAB_BMC_TEST_CONTAINER"):
        inside()
    else:
        subprocess.run([
            "docker", "run", "--rm", "-i", "--network", "none", "--cap-drop", "ALL",
            "--name", "ipmilab-bmc-test-" + secrets.token_hex(4), "--read-only",
            "--tmpfs", "/state:uid=1000,gid=1000,mode=0700", "-e", "IPMILAB_BMC_TEST_CONTAINER=1",
            "--entrypoint", "/usr/bin/python3", "ipmilab-bmc:local", "-",
        ], input=Path(__file__).read_bytes(), check=True, timeout=50)
