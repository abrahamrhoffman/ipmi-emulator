"""One BMC and one QEMU instance per Spark. QMP stays in this container."""

import contextlib
import hmac
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path("/state/vm")
RUN = Path("/state/run")
SENSORS = Path("/state/sensors")
DISK = Path("/disks/system.qcow2")
CONSOLE = ROOT / "console.log"
QMP = ROOT / "machine.qmp"
TARGETS = ("NONE", "PXE", "DISK")
FAULTS = {
    "fan-failure": ("fan", 0),
    "cpu-overheat": ("cpu", 96),
    "power-supply": ("voltage", 94),
    "memory-error": ("memory", 10),
    "disk-failure": ("disk", 0),
    "gpu-overheat": ("gpu", 98),
    "gpu-unavailable": ("gpu", 99),
    "tpu-unavailable": ("tpu", 99),
}


def save(path, text):
    temp = path.with_suffix(".tmp")
    temp.write_text(text)
    temp.replace(path)


def tail(path, count=10000):
    if not path.exists():
        return ""
    with path.open("rb") as stream:
        stream.seek(max(path.stat().st_size - count, 0))
        return stream.read(count).decode(errors="replace")


def host_memory():
    fields = {s.split(":")[0]: int(s.split()[1]) for s in Path("/proc/meminfo").read_text().splitlines()}
    return {k: fields[k] // 1024 for k in ("MemTotal", "MemAvailable")}


def boot_value(words):
    if (
        len(words) != 3
        or words[0] not in TARGETS
        or words[1] not in ("ONCE", "PERSISTENT")
        or words[2] not in ("UEFI", "BIOS")
    ):
        raise ValueError("invalid boot flags")
    return " ".join(words)


def command_line(env, order, firmware, variables):
    arm = env["ARCH"] == "aarch64"
    kvm = arm and env.get("ACCEL", "kvm") == "kvm"
    disk, nic = (2, 1) if order == "PXE" else (1, 2)
    args = [
        "qemu-system-" + env["ARCH"],
        "-name",
        env["NODE_NAME"],
        "-L",
        "/usr/share/qemu",
        "-nodefaults",
        "-S",
        "-display",
        "none",
        "-uuid",
        env["IPMI_GUID"],
        "-machine",
        "virt,gic-version=3" if arm else "q35",
        "-accel",
        "kvm" if kvm else "tcg,thread=multi",
        "-cpu",
        "host" if kvm else "max",
        "-smp",
        env["VCPUS"],
        "-m",
        env["MEMORY_MIB"],
        "-action",
        "reboot=shutdown",
        "-qmp",
        f"unix:{QMP},server=on,wait=off",
        "-drive",
        f"if=pflash,format=raw,unit=0,file={firmware},readonly=on",
        "-drive",
        f"if=pflash,format=raw,unit=1,file={variables}",
        "-drive",
        f"if=none,format=qcow2,id=disk,file={DISK},discard=unmap",
        "-device",
        f"virtio-blk-pci,drive=disk,serial={env['NODE_NAME']},bootindex={disk}",
        "-netdev",
        "tap,id=net0,ifname=tap0,script=no,downscript=no,vhost=off",
        "-device",
        f"virtio-net-pci,mac={env['MAC']},netdev=net0,romfile=,bootindex={nic}",
        "-device",
        "virtio-gpu-pci,romfile=",
        "-chardev",
        "socket,id=kcs,host=127.0.0.1,port=9002,reconnect-ms=1000",
        "-device",
        "ipmi-bmc-extern,id=bmc0,chardev=kcs",
        "-chardev",
        f"socket,id=uart,host=127.0.0.1,port=9003,server=on,wait=off,logfile={CONSOLE},logappend=on",
        "-serial",
        "chardev:uart",
        "-device",
        "virtio-serial-pci,id=vserial",
    ]
    if arm:
        # Debian AAVMF lacks a native PXE entry. Boot iPXE as a UEFI
        # application, then use the same DHCP and HTTP flow as x86.
        if order == "PXE":
            args += ["-kernel", "/usr/lib/ipxe/ipxe-arm64.efi"]
        args += [
            "-device",
            "pcie-pci-bridge,id=pci1",
            "-device",
            "pci-ipmi-kcs,bmc=bmc0,bus=pci1,addr=1",
        ]
    else:
        args += ["-device", "isa-ipmi-kcs,bmc=bmc0"]
    for kind in ("gpu", "tpu"):
        args += [
            "-chardev",
            f"socket,id={kind},path={RUN}/{kind}.sock,server=on,wait=off",
            "-device",
            f"virtserialport,chardev={kind},name=org.ipmilab.{kind}",
        ]
    return args


class Machine:
    def __init__(self):
        self.lock = threading.RLock()
        self.actions = queue.Queue(maxsize=8)
        self.process = self.qmp = None
        self.running = False
        self.generation = 0
        self.last_cpu = (time.monotonic(), 0)
        self.sampling = threading.Lock()
        self.load = 0
        self.activity = {"gpu": 0, "tpu": 0}
        self.state = {
            "boot": "NONE ONCE UEFI",
            "default": "DISK",
            "desired": False,
            "faults": [],
            "error": "",
            "started": 0,
        }
        self.file = ROOT / "machine.json"
        if self.file.exists():
            self.state.update(json.loads(self.file.read_text()))
        boot = self.state["boot"]
        self.state.setdefault(
            "persistent",
            boot
            if " PERSISTENT " in boot
            else "PXE PERSISTENT UEFI"
            if self.state["default"] == "PXE"
            else "NONE ONCE UEFI",
        )
        if boot.startswith("NONE "):
            self.state["boot"] = self.state["persistent"]
        self.closing = False

    def change(self, **kwargs):
        with self.lock:
            self.state.update(kwargs)
            save(self.file, json.dumps(self.state))

    def control(self, line):
        words = line.strip().split()
        with self.lock:
            if words == ["GET", "POWER"]:
                return f"OK {int(self.running)}"
            if words == ["GET", "BOOT"]:
                return "OK " + self.state["boot"]
            if words[:2] == ["SET", "BOOT"]:
                value = boot_value(words[2:])
                fallback = self.state["persistent"]
                if words[2] == "NONE":
                    fallback = value = "NONE ONCE UEFI"
                elif words[3] == "PERSISTENT":
                    fallback = value
                default = "PXE" if fallback.startswith("PXE ") else "DISK"
                self.change(boot=value, default=default, persistent=fallback)
                return "OK"
            if (
                len(words) == 3
                and words[:2] == ["SET", "POWER"]
                and words[2] in {"ON", "OFF", "SOFT", "CYCLE", "RESET"}
            ):
                if self.closing:
                    raise ValueError("worker stopping")
                self.actions.put_nowait(words[2])
                if words[2] in {"ON", "CYCLE", "RESET"}:
                    self.state["error"] = ""
                return "OK"
        raise ValueError("unsupported command")

    def started(self, flags, order):
        with self.lock:
            self.running = True
            changes = dict(error="", desired=True, last_boot=order, started=time.time())
            if self.state["boot"] == flags and " ONCE " in flags:
                changes["boot"] = self.state["persistent"]
            self.change(**changes)

    def launch(self):
        if self.running:
            return
        if host_memory()["MemAvailable"] < int(os.environ["MEMORY_MIB"]) + 4096:
            raise RuntimeError("insufficient available host memory")
        if not DISK.exists():
            subprocess.run(
                ["qemu-img", "create", "-f", "qcow2", str(DISK), os.environ["DISK_GB"] + "G"], check=True
            )
        arm = os.environ["ARCH"] == "aarch64"
        fw = "/usr/share/AAVMF/AAVMF_{}.fd" if arm else "/usr/share/OVMF/OVMF_{}_4M.fd"
        variables = ROOT / "vars.fd"
        if not variables.exists():
            shutil.copyfile(fw.format("VARS"), variables)
        flags = self.state["boot"]
        order = flags.split()[0]
        if order == "NONE":
            order = self.state["default"]
        elif self.state["started"]:
            # BootNext has precedence over fw_cfg. Remove it offline on overrides.
            result = subprocess.run(
                ["virt-fw-vars", "-i", str(variables), "--print"], capture_output=True, check=True
            )
            if b"BootNext" in result.stdout:
                staged = ROOT / "vars.new"
                subprocess.run(
                    ["virt-fw-vars", "-i", str(variables), "--delete", "BootNext", "-o", str(staged)],
                    check=True,
                )
                staged.replace(variables)
        for f in (QMP, RUN / "gpu.sock", RUN / "tpu.sock"):
            f.unlink(missing_ok=True)
        if CONSOLE.exists() and CONSOLE.stat().st_size > 8_000_000:
            CONSOLE.replace(ROOT / "console.prev")
        args = command_line(os.environ, order, fw.format("CODE"), variables)
        with (ROOT / "qemu.log").open("ab") as log:
            self.process = proc = subprocess.Popen(args, stderr=log, stdout=log)
        self.generation += 1
        self.qmp = sock = socket.socket(socket.AF_UNIX)
        sock.settimeout(8)
        for _ in range(150):
            if proc.poll() is not None:
                raise RuntimeError(tail(ROOT / "qemu.log", 450))
            try:
                sock.connect(str(QMP))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.05)
        stream = sock.makefile("rb")
        if "QMP" not in json.loads(stream.readline()):
            raise RuntimeError("QMP greeting missing")
        for cmd in ("qmp_capabilities", "cont", "query-status"):
            self.send(cmd)
            while True:
                response = json.loads(stream.readline())
                if "error" in response:
                    raise RuntimeError(str(response))
                if "return" in response:
                    break
        if not response["return"]["running"]:
            raise RuntimeError("vCPUs did not start")
        sock.settimeout(None)
        self.started(flags, order)
        threading.Thread(target=self.watch, args=(stream, proc, self.generation), daemon=True).start()

    def send(self, command):
        self.qmp.sendall(json.dumps({"execute": command}).encode() + b"\r\n")

    def watch(self, stream, proc, generation):
        reason = "unexpected QEMU exit"
        try:
            with stream:
                for line in stream:
                    event = json.loads(line)
                    if event.get("event") == "SHUTDOWN":
                        reason = event["data"]["reason"]
        except (OSError, ValueError):
            reason = "QMP lost"
        if proc.poll() is None:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.terminate()
        self.actions.put((generation, reason))

    def stop(self):
        self.generation += 1
        if self.process and self.process.poll() is None:
            with contextlib.suppress(OSError, AttributeError):
                self.send("quit")
            try:
                self.process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.qmp:
            self.qmp.close()
        self.process = self.qmp = None
        self.running = False

    def loop(self):
        if self.state["desired"]:
            self.actions.put("ON")
        while True:
            if self.closing:
                if self.running and self.process.poll() is None:
                    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                        self.send("system_powerdown")
                        self.process.wait(timeout=21)
                self.stop()
                return
            try:
                action = self.actions.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                if isinstance(action, tuple):
                    gen, reason = action
                    if gen != self.generation:
                        continue
                    self.stop()
                    if reason == "guest-reset":
                        self.launch()
                    else:
                        self.change(desired=False, error="" if reason == "guest-shutdown" else reason)
                elif action == "SOFT":
                    if self.running:
                        self.send("system_powerdown")
                else:
                    if action != "ON":
                        self.stop()
                    if action != "OFF":
                        self.launch()
                    else:
                        self.change(desired=False, error="")
            except Exception as exc:
                traceback.print_exc()
                self.stop()
                self.change(error=str(exc), desired=False)
            finally:
                self.actions.task_done()

    def measure(self):
        with self.sampling:
            self._sample()

    def _sample(self):
        proc = self.process
        now = time.monotonic()
        self.load = 0
        if proc and proc.poll() is None:
            data = Path(f"/proc/{proc.pid}/stat").read_text().split(") ", 1)[1].split()
            cpu = (int(data[11]) + int(data[12])) / os.sysconf("SC_CLK_TCK")
            last, prev = self.last_cpu
            self.load = round(
                min(100, max(0, 100 * (cpu - prev) / (now - last) / int(os.environ["VCPUS"])))
            )
            self.last_cpu = now, cpu
        sensors = dict(
            temperature=32 + self.load // 8,
            cpu=30 + self.load // 3,
            fan=18 + self.load // 6,
            voltage=120,
            memory=100,
            disk=100,
            gpu=35,
            tpu=35,
        )
        for kind, until in self.activity.items():
            sensors[kind] += 28 if now < until else 0
            sensors[kind + "_fault"] = int(kind + "-unavailable" in self.state["faults"])
        for fault in self.state["faults"]:
            sensor, val = FAULTS[fault]
            sensors[sensor] = val
        for key, val in sensors.items():
            path = SENSORS / key
            content = str(val) + "\n"
            if not path.exists() or path.read_text() != content:
                save(path, content)
        self.sensors = sensors

    def poll(self):
        while not self.closing:
            with contextlib.suppress(FileNotFoundError, ProcessLookupError):
                self.measure()
            time.sleep(1)

    def status(self):
        try:
            accelerator = self.accel({"op": "status"}, 2)
        except (OSError, ValueError):
            accelerator = {"ok": False, "cuda": False, "guest": {}}
        return dict(
            self.state,
            power=self.running,
            load=self.load,
            sensors=self.sensors,
            accelerator=accelerator,
            host=host_memory(),
            free_gib=shutil.disk_usage("/disks").free >> 30,
            **{
                k.lower(): os.environ[k]
                for k in (
                    "NODE_NAME",
                    "INDEX",
                    "ARCH",
                    "MAC",
                    "MEMORY_MIB",
                    "VCPUS",
                    "DISK_GB",
                    "IPMI_ADDRESS",
                    "IPMI_PORT",
                )
            },
        )

    @staticmethod
    def accel(body, timeout):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(timeout)
            client.connect(str(RUN / "workload.sock"))
            client.sendall(json.dumps(body).encode() + b"\n")
            result = json.loads(client.makefile("rb").readline(65536))
            if not result["ok"]:
                raise ValueError(result.get("error", "workload failed"))
            return result

    def call(self, op, body):
        if op == "status":
            return self.status()
        if op == "console":
            log = re.sub(
                r"(?i)([\w.-]*(?:token|password|secret)[\w.-]*=)\S+",
                r"\1[redacted]",
                tail(CONSOLE, 32000),
            )
            return {"log": log}
        if op == "fault":
            fault = body.get("name")
            if fault not in (*FAULTS, "clear"):
                raise ValueError("unknown fault")
            self.change(faults=[] if fault == "clear" else sorted(set(self.state["faults"]) | {fault}))
            self.measure()
            return self.status()
        if op == "workload":
            kind = body["device"].split("-")[0]
            if kind not in ("gpu", "tpu", "graphics", "kcs"):
                raise ValueError("unknown workload")
            if kind != "kcs":
                self.activity["gpu" if kind == "graphics" else kind] = time.monotonic() + 12
            return self.accel(body, 120)
        raise ValueError("unknown method")


class Control(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        try:
            answer = machine.control(self.rfile.readline(256).decode("ascii"))
        except (ValueError, queue.Full, OSError) as exc:
            answer = "ERR " + str(exc)
        self.wfile.write((answer + "\n").encode())


class WorkerAPI(BaseHTTPRequestHandler):
    def do_POST(self):
        if not hmac.compare_digest(self.headers.get("Authorization", ""), self.server.key):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 8192:
                raise ValueError("invalid size")
            response = machine.call(self.path[1:], json.loads(self.rfile.read(size)))
            code = 200
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
            response, code = {"error": str(exc)}, 400
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())


if __name__ == "__main__":
    os.umask(0o077)
    machine = Machine()
    machine.measure()
    control = Path("/state/control/control.sock")
    control.unlink(missing_ok=True)
    local = socketserver.UnixStreamServer(str(control), Control)
    http = ThreadingHTTPServer(("10.77.254." + str(int(os.environ["INDEX"]) + 1), 9377), WorkerAPI)
    http.key = "Bearer " + Path("/key").read_text().strip()
    for task in (local.serve_forever, http.serve_forever, machine.poll):
        threading.Thread(target=task, daemon=True).start()

    def shutdown(*_):
        machine.closing = True

    signal.signal(signal.SIGTERM, shutdown)
    machine.loop()
