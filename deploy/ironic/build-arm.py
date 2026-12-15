#!/usr/bin/env python3
"""Run a temporary ARM DIB builder under KVM. Only SSH within this container."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import time

ROOT = Path(os.getenv("LAB_ROOT", "/var/lib/ipmi-lab"))
ASSETS = ROOT / "assets"
BUILD = Path("/opt/lab")
TARGET = "debian@127.0.0.1"
OPTIONS = ["-oBatchMode=yes", "-oStrictHostKeyChecking=accept-new", "-oConnectTimeout=3",
           "-oUserKnownHostsFile=known_hosts", "-i", "builder.id"]
SSH = ["ssh", "-p", "2222", *OPTIONS, TARGET]
SCP = ["scp", "-P", "2222", *OPTIONS]
NAMES = ["ipa-arm64.kernel", "ipa-arm64.initramfs"]


def run(*cmd):
    subprocess.run(cmd, check=True)


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main():
    if all((ASSETS / n).is_file() for n in NAMES):
        run("sha256sum", "-c", "ipa-arm64.sha256")
        return
    if not (ASSETS / "builder-arm64.qcow2").exists():
        raise SystemExit("Run fetch-assets.py before the builder")
    with tempfile.TemporaryDirectory(prefix="arm-ipa-") as work:
        os.chdir(work)
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "builder.id")
        Path("user-data").write_text("#cloud-config\nssh_authorized_keys:\n  - " +
                                     Path("builder.id.pub").read_text() +
                                     "write_files:\n  - path: /etc/ipmi-lab-builder\n    content: ephemeral\n")
        Path("meta-data").write_text("instance-id: ipa-build\nlocal-hostname: ipa-build\n")
        run("genisoimage", "-quiet", "-V", "cidata", "-J", "-r", "-o", "seed.iso", "user-data", "meta-data")
        run("qemu-img", "create", "-f", "qcow2", "-b", ASSETS / "builder-arm64.qcow2", "-F", "qcow2", "disk.qcow2", "24G")
        run("cp", "/usr/share/AAVMF/AAVMF_VARS.fd", "vars.fd")
        qemu = subprocess.Popen([
            "qemu-system-aarch64", "-machine", "virt,accel=kvm", "-cpu", "host",
            "-m", "6144", "-smp", "3", "-nodefaults", "-display", "none", "-serial", "stdio",
            "-drive", "if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/AAVMF/AAVMF_CODE.fd",
            "-drive", "if=pflash,format=raw,unit=1,file=vars.fd",
            "-drive", "file=disk.qcow2,format=qcow2,if=virtio",
            "-drive", "file=seed.iso,format=raw,if=virtio,readonly=on",
            "-device", "virtio-rng-pci", "-nic", "user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:2222-:22",
        ], stdin=subprocess.DEVNULL)
        try:
            for _ in range(120):
                if qemu.poll() is not None:
                    raise RuntimeError("QEMU builder stopped before SSH")
                if not subprocess.call([*SSH, "true"], stderr=subprocess.DEVNULL):
                    break
                time.sleep(2)
            else:
                raise RuntimeError("Builder SSH unavailable")
            run(*SCP, BUILD / "build-ipa.sh", BUILD / "constraints.txt", TARGET + ":/tmp/")
            run(*SSH, "sudo bash /tmp/build-ipa.sh")
            for name in NAMES:
                run(*SCP, TARGET + ":output/" + name, name)
                if Path(name).stat().st_size < 1024**2:
                    raise RuntimeError("Invalid IPA output")
            with (ASSETS / "ipa-arm64.sha256").open("w") as manifest:
                for name in NAMES:
                    run("cp", name, ASSETS / (name + ".part"))
                    (ASSETS / (name + ".part")).replace(ASSETS / name)
                    manifest.write(f"{sha256(ASSETS / name)}  {name}\n")
        finally:
            qemu.terminate()
            qemu.wait(timeout=20)


if __name__ == "__main__":
    os.chdir(ASSETS)
    main()
