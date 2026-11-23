"""Paired Bluetooth devices, to spot Bluetooth Low Energy ones (Marvell 88W8897 firmware bug)."""
from __future__ import annotations

import re
import time

from .. import sysfs

_MAC = r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}"
_UUID16 = re.compile(r"\(0000([0-9a-fA-F]{4})-0000-1000-8000-00805f9b34fb\)")
_cache: tuple[float, list[dict] | None] | None = None


def is_le(info: str) -> bool:
    """Is this `bluetoothctl info` output a Bluetooth Low Energy device? Deliberately conservative.

    A device counts as LE when it looks LE (a random address, or at least one GATT service UUID in 0x1800-0x18FF such
    as HID over GATT or Battery Service) AND it lists no classic Bluetooth profile UUID (0x1100-0x12FF: audio, hands-
    free, serial port, classic HID, PnP information ...). Anything with a classic profile is dual-mode or classic and is
    NOT counted, so headphones and phones are never reported. Devices that only show vendor (128-bit) UUIDs on a public
    address are not counted either. bluez 5.85 shows the address type in the first line, "Device <mac> (random)"; older
    or newer versions print an "AddressType: random" line, so both are read.
    """
    uuids = [int(u, 16) for u in _UUID16.findall(info)]
    if any(0x1100 <= u <= 0x12FF for u in uuids):
        return False
    random_addr = bool(re.match(r"\s*Device\s+\S+\s+\(random\)", info)) or bool(re.search(r"^\s*AddressType:\s*random", info, re.M))
    return random_addr or any(0x1800 <= u <= 0x18FF for u in uuids)


def _paired_lines() -> str:
    r = sysfs.run(["bluetoothctl", "devices", "Paired"], timeout=5)
    if r.returncode != 0 or not r.stdout.strip():
        r = sysfs.run(["bluetoothctl", "paired-devices"], timeout=5)     # bluez before 5.65
    return r.stdout


def paired_le_devices(use_cache: bool = True) -> list[dict] | None:
    """[{"mac", "name"}] for paired LE devices, [] if none, None when bluetoothctl isn't installed."""
    global _cache
    if not sysfs.have("bluetoothctl"):
        return None
    if use_cache and _cache and time.monotonic() - _cache[0] < 10:
        return _cache[1]
    out = []
    for ln in _paired_lines().splitlines():
        m = re.match(rf"\s*Device\s+({_MAC})\s*(.*)$", ln)
        if not m:
            continue
        mac, name = m.group(1), m.group(2).strip()
        info = sysfs.run(["bluetoothctl", "info", mac], timeout=5).stdout
        if is_le(info):
            nm = re.search(r"^\s*Name:\s*(.+)$", info, re.M)
            out.append({"mac": mac, "name": (nm.group(1).strip() if nm else name) or mac})
    _cache = (time.monotonic(), out)
    return out


def clear_cache() -> None:
    global _cache
    _cache = None
