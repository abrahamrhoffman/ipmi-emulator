"""Configure a single OpenIPMI BMC and replace this process with ipmi_sim."""

import ipaddress
import os
from pathlib import Path
import re
import subprocess
import uuid


STATE = Path("/state/bmc")
INPUTS = Path("/state/sensors")
# Input, label, IPMI sensor type, base unit, decimal exponent, initial raw
# reading, lower noncritical/critical, upper noncritical/critical.
SENSORS = (
    ("temperature", "Board Temp", 1, "degrees_C", 0, 36, None, (70, 85)),
    ("fan", "System Fan", 4, "RPM", 2, 18, (10, 6), None),
    ("voltage", "PSU Voltage", 2, "Volts", -1, 120, (114, 108), (126, 132)),
    ("cpu", "CPU Temp", 1, "degrees_C", 0, 45, None, (70, 85)),
    ("gpu", "GPU Temp", 1, "degrees_C", 0, 41, None, (70, 85)),
    ("tpu", "TPU Temp", 1, "degrees_C", 0, 38, None, (70, 85)),
    ("memory", "Memory Health", 12, "unspecified", 0, 100, (85, 50), None),
    ("disk", "Disk Health", 13, "unspecified", 0, 100, (85, 50), None),
)


def checked(name, pattern, default=""):
    value = os.getenv(name, default)
    if not re.fullmatch(pattern, value):
        raise SystemExit(f"Invalid or missing {name}")
    return value


def lan_config(node, guid):
    user = checked("IPMI_USER", r"[A-Za-z0-9_.@-]{1,16}", "ipmilab")
    path = Path(os.getenv("IPMI_PASSWORD_FILE", "/run/secrets/ipmi_password"))
    secret = path.read_bytes().rstrip(b"\r\n")
    if not re.fullmatch(rb"[!-~]{16,20}", secret):
        raise SystemExit("IPMI password must contain 16 to 20 printable non-space ASCII characters")
    port = int(os.getenv("IPMI_PORT", "9623"))
    if not 1024 <= port <= 65535:
        raise SystemExit("IPMI_PORT must be an unprivileged UDP port")
    bind = ipaddress.IPv4Address(os.getenv("IPMI_BIND", "0.0.0.0"))
    os.environ["IPMI_ADDRESS"] = str(ipaddress.IPv4Address(os.getenv("IPMI_ADDRESS", "127.0.0.1")))
    os.environ["IPMI_MAC"] = checked(
        "IPMI_MAC", r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}",
        (b"\x02" + guid.bytes[-5:]).hex(":"),
    )
    # Hexadecimal fixed-width fields avoid LAN configuration quoting and truncation.
    return f"""name "{node}"
set_working_mc 0x20
startlan 1
  addr {bind} {port}
  priv_limit admin
  guid {guid.bytes[::-1].hex()}
endlan
serial 15 127.0.0.1 9002 codec VM
sol "tcp:127.0.0.1:9003" 115200 history=65536
user 2 true {user.encode().hex().ljust(32, "0")} {secret.hex().ljust(40, "0")} admin 10
loadlib "/usr/local/bin/control.so" ""
"""


def checksum(data):
    return bytes([(-sum(data)) & 255])


def product_fru(node, guid):
    """IPMI FRU common header and an aligned product information area."""
    header = bytes((1, 0, 0, 0, 1, 0, 0))
    area = bytearray((1, 0, 0))
    fields = ("IPMI Lab", node, "QEMU", "1.0", guid.hex, node, "")
    for field in fields:
        encoded = field.encode("ascii")
        # A one-byte text field (0xc1) is the end marker.
        if len(encoded) == 1:
            encoded += b" "
        area.append(0xC0 | len(encoded))
        area.extend(encoded)
    area.append(0xC1)
    area.extend(bytes(-(len(area) + 1) % 8))
    area[1] = (len(area) + 1) // 8
    return (header + checksum(header) + area + checksum(area)).ljust(256, b"\0")


def sensor_records(number, sensor):
    key, label, kind, unit, exponent, initial, lower, upper = sensor
    path = INPUTS / key
    if not path.exists():
        path.write_text(f"{initial}\n")
    thresholds = dict(zip(("lnc", "lc"), lower or ()))
    thresholds.update(zip(("unc", "uc"), upper or ()))
    values = [thresholds.get(k, 0) for k in ("unr", "uc", "unc", "lnr", "lc", "lnc")]
    enabled = "".join("1" if v else "0" for v in values)
    events = ((1 << 0) | (1 << 2) if lower else 0) | ((1 << 7) | (1 << 9) if upper else 0)
    mask = f"{events:015b}"
    commands = [
        f'sensor_add 0x20 0 {number} {kind} 1 poll 1000 file "{path}" base=10',
        f'sensor_set_threshold 0x20 0 {number} readable {enabled} ' + " ".join(map(str, values)),
        f'sensor_set_event_support 0x20 0 {number} enable scanning per-state {mask} {mask} {mask} {mask}',
    ]
    sdr = [
        "sdr type 1", "sensor_owner_id 0x20", "sensor_owner_lun 0", "channel_number 0",
        f"sensor_number {number}", "entity_id system_board", "entity_instance 1",
        f"sensor_type {kind}", "init_scanning true", "init_events true", "init_sensor_type true",
        "default_event_gen_on true", "default_sensor_scan_on true", "sensor_auto_rearm true",
        "sensor_threshold_access readable", "sensor_event_msg_ctrl per_state",
        "event_reading_type_code 1", "analog_data_format unsigned", f"base_unit {unit}",
        f'percentage {"true" if unit == "unspecified" else "false"}', "linearization linear",
        "sensor_direction input", f"r_exp {exponent}", "m 1", "b 0", "sensor_maximum 255",
        f'id_string "{label}"',
    ]
    for key, value in thresholds.items():
        edge = "gl" if key.startswith("l") else "gh"
        sdr.extend([f"{key}_thrsh_readable true", f"{key}_thresh {value}",
                    f"assert_{key}{edge} true", f"deassert_{key}{edge} true"])
    return commands, sdr + ["endsdr"]


def initialize(node, guid):
    repository = STATE / "ipmi_sim" / node
    repository.mkdir(parents=True, exist_ok=True)
    INPUTS.mkdir(exist_ok=True)
    fru = STATE / "product.fru"
    fru.write_bytes(product_fru(node, guid))
    commands = [
        "mc_setbmc 0x20", "mc_add 0x20 0 no-device-sdrs 1 2 0 0x9f 0 1 persist_sdr",
        "sel_enable 0x20 1024 0x0a", f'mc_add_fru_data 0x20 0 256 file 0 "{fru}"',
        "sensor_add 0x20 0 0 35 0x6f event-only",
    ]
    sdrs = []
    for index, sensor in enumerate(SENSORS, start=1):
        cmd, sdr = sensor_records(index, sensor)
        commands += cmd
        sdrs += sdr
    commands.append("mc_enable 0x20")
    (STATE / "node.emu").write_text("\n".join(commands) + "\n")
    source = STATE / "sensors.sdrs"
    source.write_text("\n".join(sdrs) + "\n")
    subprocess.run(["sdrcomp", "-o", repository / "sdr.20.new", source], check=True)
    (repository / "sdr.20.new").replace(repository / "sdr.20.main")


def main():
    os.umask(0o077)
    node = checked("NODE_NAME", r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}")
    guid = uuid.UUID(os.getenv("IPMI_GUID", str(uuid.uuid5(uuid.NAMESPACE_DNS, node))))
    lan = lan_config(node, guid)
    initialize(node, guid)
    # No secret in argv, environment, volumes, or the container's writable layer.
    fd = os.memfd_create("lan.conf", 0)
    os.write(fd, lan.encode("ascii"))
    os.lseek(fd, 0, os.SEEK_SET)
    os.execvp("ipmi_sim", ["ipmi_sim", "-n", "-c", f"/proc/self/fd/{fd}",
                           "-f", str(STATE / "node.emu"), "-s", str(STATE)])


if __name__ == "__main__":
    main()
