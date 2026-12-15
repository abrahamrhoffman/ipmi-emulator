#!/bin/bash
# Everything below runs only in the isolated provisioning namespace.
set -euo pipefail
umask 027
root="${LAB_ROOT:-/var/lib/ipmi-lab}"
ip -4 -o address show dev br-pxe | grep -q 'inet 10.77.0.1/24 ' || {
    echo "Expected 10.77.0.1/24 on br-pxe" >&2; exit 1;
}
mkdir -p "$root"/{assets,httpboot,tftpboot,locks,images,ironic} /etc/ironic
for arch in arm64 amd64; do
    install -m644 /usr/lib/ipxe/ipxe-$arch.efi "$root"/tftpboot/
done
cat > /etc/ironic/ironic.conf <<EOF
[DEFAULT]
host = lab-controller
state_path = $root/ironic
auth_strategy = http_basic
http_basic_auth_user_file = /etc/ironic/htpasswd
rpc_transport = none
enabled_hardware_types = ipmi
enabled_boot_interfaces = ipxe
enabled_network_interfaces = noop
default_network_interface = noop
enabled_deploy_interfaces = direct
enabled_inspect_interfaces = agent
default_inspect_interface = agent
enabled_raid_interfaces = no-raid
enabled_storage_interfaces = noop
enabled_vendor_interfaces = no-vendor
[api]
host_ip = 10.77.0.1
port = 6385
public_endpoint = http://10.77.0.1:6385
[database]
connection = sqlite:///$root/ironic/lab.sqlite
[oslo_concurrency]
lock_path = $root/locks
[service_catalog]
endpoint_override = http://10.77.0.1:6385
[conductor]
force_power_state_during_sync = false
automated_clean = true
clean_callback_timeout = 3600
deploy_callback_timeout = 3600
inspect_wait_timeout = 3600
[dhcp]
dhcp_provider = none
[agent]
image_download_source = http
[pxe]
tftp_root = $root/tftpboot
tftp_server = 10.77.0.1
tftp_master_path = $root/cache/ramdisk
instance_master_path = $root/cache/instance
images_path = $root/images
image_cache_size = 10000
ipxe_bootfile_name_by_arch = aarch64:ipxe-arm64.efi,x86_64:ipxe-amd64.efi
boot_retry_timeout = 1200
[deploy]
erase_devices_priority = 0
erase_devices_metadata_priority = 10
http_root = $root/httpboot
http_url = http://10.77.0.1:8081
EOF
python3 - <<'PY'
import bcrypt
from pathlib import Path
password = Path("/run/secrets/ironic").read_bytes().strip()
if len(password) < 16:
    raise SystemExit("Missing or short Ironic API password")
Path("/etc/ironic/htpasswd").write_bytes(b"operator:" + bcrypt.hashpw(password, bcrypt.gensalt(rounds=8)) + b"\n")
PY
cat > /etc/ironic/dnsmasq.conf <<EOF
port=0
interface=br-pxe
bind-interfaces
except-interface=lo
listen-address=10.77.0.1
dhcp-range=10.77.0.0,static,255.255.255.0,12h
dhcp-host=52:54:00:77:00:11,10.77.0.11,node-arm-01
dhcp-host=52:54:00:77:00:12,10.77.0.12,node-x86-01
dhcp-ignore=tag:!known
dhcp-option=3
dhcp-option=6
dhcp-match=set:ipxe,175
dhcp-userclass=set:ipxe,iPXE
dhcp-match=set:amd64,option:client-arch,7
dhcp-match=set:amd64,option:client-arch,9
dhcp-match=set:arm64,option:client-arch,11
dhcp-boot=tag:arm64,tag:!ipxe,ipxe-arm64.efi
dhcp-boot=tag:amd64,tag:!ipxe,ipxe-amd64.efi
dhcp-boot=tag:ipxe,http://10.77.0.1:8081/boot.ipxe
dhcp-leasefile=/tmp/lab-dnsmasq.leases
log-dhcp
log-facility=-
enable-tftp=br-pxe
tftp-root=$root/tftpboot
EOF
# dnsmasq drops privileges. Never expose the DB or secrets through a web root.
chmod 711 "$root"
chmod 755 "$root/tftpboot"
dnsmasq --test --conf-file=/etc/ironic/dnsmasq.conf
if [[ ! -s "$root/ironic/lab.sqlite" ]]; then
    ironic-dbsync --config-file /etc/ironic/ironic.conf create_schema
else
    ironic-dbsync --config-file /etc/ironic/ironic.conf upgrade
fi
trap 'kill $(jobs -pr) 2>/dev/null || true' EXIT
trap 'exit 0' TERM INT
dnsmasq -k --conf-file=/etc/ironic/dnsmasq.conf &
python3 -m http.server 8081 --bind 10.77.0.1 --directory "$root/httpboot" &
ironic --config-file /etc/ironic/ironic.conf &
lab-ironic serve &
wait -n
exit 1
