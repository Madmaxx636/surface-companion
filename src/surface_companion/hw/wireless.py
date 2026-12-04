"""Wi-Fi and Bluetooth state, for the Marvell 88W8897 advisories."""
from __future__ import annotations

import re
import time

from .. import sysfs

_sae_cache: tuple[float, list[str]] | None = None
_CON_LINE = re.compile(r"^(?P<name>(?:[^:\\]|\\.)*):(?P<type>[^:]*)$")


def bluetooth_enabled() -> bool:
    """A Bluetooth radio exists and is neither soft- nor hard-blocked (rfkill)."""
    for d in sysfs.glob("/sys/class/rfkill/rfkill*"):
        if sysfs.read(d / "type") == "bluetooth" and sysfs.read(d / "soft") == "0" and sysfs.read(d / "hard") == "0":
            return True
    return False


def wifi_interfaces() -> list[str]:
    return [d.name for d in sysfs.glob("/sys/class/net/*")
            if sysfs.p(d / "wireless").exists() or sysfs.p(d / "phy80211").exists()]


def connected_freq_mhz() -> float | None:
    """Frequency of the connected Wi-Fi link in MHz (2412 = 2.4 GHz channel 1, 5240 = 5 GHz), None if not connected."""
    if not sysfs.have("iw"):
        return None
    for iface in wifi_interfaces():
        out = sysfs.run(["iw", "dev", iface, "link"], timeout=5).stdout
        m = re.search(r"^\s*freq:\s*([\d.]+)", out, re.M)
        if m:
            return float(m.group(1))
    return None


def on_2ghz_with_bluetooth() -> bool:
    """The situation the wiki warns about: Bluetooth on while Wi-Fi is connected on the 2.4 GHz band."""
    if not bluetooth_enabled():
        return False
    f = connected_freq_mhz()
    return f is not None and f < 3000


def _unescape(terse: str) -> str:
    """nmcli -t escapes ':' and '\\' in values with a backslash."""
    return re.sub(r"\\(.)", r"\1", terse)


def sae_connections(use_cache: bool = True) -> list[str]:
    """Names of saved Wi-Fi connections that use WPA3 (key-mgmt `sae`). Empty if NetworkManager isn't there."""
    global _sae_cache
    if not sysfs.have("nmcli"):
        return []
    if use_cache and _sae_cache and time.monotonic() - _sae_cache[0] < 10:
        return _sae_cache[1]
    found: list[str] = []
    for ln in sysfs.run(["nmcli", "-t", "-f", "NAME,TYPE", "con", "show"], timeout=10).stdout.splitlines():
        m = _CON_LINE.match(ln)
        if not m or m.group("type") not in ("802-11-wireless", "wifi"):      # older nmcli says 802-11-wireless, newer wifi
            continue
        name = _unescape(m.group("name"))
        kms = sysfs.run(["nmcli", "-g", "802-11-wireless-security.key-mgmt", "con", "show", "id", name], timeout=10).stdout
        if any(k.strip() == "sae" for k in kms.splitlines()) and name not in found:
            found.append(name)
    _sae_cache = (time.monotonic(), found)
    return found


def clear_sae_cache() -> None:
    global _sae_cache
    _sae_cache = None
