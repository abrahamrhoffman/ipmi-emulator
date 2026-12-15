#!/bin/bash
# Run as root inside the disposable ARM builder VM, never on the host.
set -euo pipefail
test "$(uname -m)" = aarch64
test -f /etc/ipmi-lab-builder
export DEBIAN_FRONTEND=noninteractive
cloud-init status --wait || test "$?" = 2
apt-get update
apt-get install -y --no-install-recommends debootstrap git python3-venv python3-dev \
    qemu-utils kpartx parted gdisk e2fsprogs dosfstools xfsprogs sudo curl \
    ca-certificates rsync uuid-runtime cpio xz-utils pigz zstd grub-common \
    lsb-release file gnupg debian-archive-keyring util-linux build-essential \
    libssl-dev libffi-dev squashfs-tools
python3 -m venv /opt/dib
# shellcheck source=/dev/null
source /opt/dib/bin/activate
pip install -c /tmp/constraints.txt diskimage-builder==3.42.0 ironic-python-agent-builder==7.4.1
export DIB_RELEASE=trixie ARCH=arm64 ELEMENTS_PATH=/opt/dib/share/ironic-python-agent-builder/dib
export DIB_REPOREF_ironic_python_agent=f0f9d6ccccab5b9bdfb09834434b93fdaeca25a9
export DIB_REPOREF_requirements=628d6fd3eb75fe22314916bf18614eb0bd0626a5
export DIB_IPA_COMPRESS_CMD='pigz -p 2' DIB_IPA_COMPRESS_COMMAND='pigz -p 2'
export DIB_REPOREF_glean=642fffe0203a8ffcc2443db529af49f54fb3b94f
mkdir -p /home/debian/output
chown debian:debian /home/debian/output
cd /home/debian/output
sudo -E -H -u debian env PATH="$PATH" disk-image-create -a arm64 -o ipa-arm64 \
    ironic-python-agent-ramdisk debian-minimal
file ipa-arm64.*
