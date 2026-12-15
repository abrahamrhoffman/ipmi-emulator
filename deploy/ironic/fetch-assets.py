#!/usr/bin/env python3
"""Fetch verified guest and deploy images before joining the isolated PXE network."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys

D = "https://cloud.debian.org/images/cloud/trixie/20261130-2678/debian-13-{}-20261130-2678.qcow2"
IPA = "https://tarballs.openstack.org/ironic-python-agent/dib/files/ipa-debian-stable-2026.2."
FILES = {
    "builder-arm64.qcow2": (D.format("genericcloud-arm64"), "8254d49dc756d25f7b0f4cf867eeef535882603734e8db258670da42e29cc58dc0c0b72792ae4be26a64aa75d9be80c608cba7e5928822f36394ea2b5ae7a050"),
    "debian-arm64.qcow2": (D.format("generic-arm64"), "cb7b8eeebba4ba932fbae212e4753d01ea6df1886d896ce8aee90200744bae7ef9b737de117ac9c3fd89b65a1c282f0fbaf3143769d00c619390c9c3117c052f"),
    "debian-amd64.qcow2": (D.format("generic-amd64"), "34df5beb4e112480ee30c205083cc0890ca2b9f27471b15dcf183799c3c5a547ce0b5fa75fcf1447a353ba077a9da1fee2820ef147027a977c57ffc3f8fe7af0"),
    "ipa-amd64.kernel": (IPA + "kernel", "f080f76ab2012d27d408635dab803f4cda43f706639c8f98515702762df60b2d"),
    "ipa-amd64.initramfs": (IPA + "initramfs", "b455305c3778f6d26813e99abba88d882b35a8855910c59929620c82dde71a04"),
}


# Hashes recorded after apt-secure validation of the Debian 13 arm64 and
# amd64 indexes. Do not use a mutable package list inside the guests.
POOLS = {"freeipmi-common": "f/freeipmi", "libfreeipmi17": "f/freeipmi",
         "ipmitool": "i/ipmitool", "libgcrypt20": "libg/libgcrypt20",
         "libgpg-error0": "libg/libgpg-error"}
for row in Path(__file__).with_name("guest-tools.sha256").read_text().splitlines():
    checksum, path = row.split()
    package = Path(path).name
    pool = POOLS[package.split("_")[0]]
    FILES["guest-tools/" + path] = (f"https://deb.debian.org/debian/pool/main/{pool}/{package}", checksum)


def digest(file, algo):
    x = hashlib.new(algo)
    with file.open('rb') as stream:
        while chunk := stream.read(1024**2):
            x.update(chunk)
    return x.hexdigest()


def fetch(root, names):
    root.mkdir(exist_ok=True, parents=True)
    for name in names:
        url, expected = FILES[name]
        dst = root / name
        dst.parent.mkdir(exist_ok=True, parents=True)
        temp = root / (name + ".part")
        algo = "sha512" if len(expected) == 128 else "sha256"
        if not dst.exists():
            subprocess.run(["curl", "-fLsS", "--proto", "=https", "--retry", "4",
                            "--max-time", "1800", "-o", str(temp), url], check=True)
            if digest(temp, algo) != expected:
                raise RuntimeError(f"Checksum mismatch for {url}. Review the signed upstream release before updating the lock.")
            temp.rename(dst)
        elif digest(dst, algo) != expected:
            raise RuntimeError(f"Existing asset {dst} differs from the release lock")
        print(f"Verified {name}", flush=True)


if __name__ == "__main__":
    fetch(Path(os.getenv("LAB_ROOT", "/var/lib/ipmi-lab")) / "assets",
          sys.argv[1:] or FILES)
