"""Motion and light sensors, and the pieces that turn them into automatic screen rotation.

The kernel exposes the accelerometer and ambient light sensor as IIO devices. The desktop gets rotation from
iio-sensor-proxy, which reads them. Some models also report tablet mode through an input device.
"""
from __future__ import annotations

import re

from .. import sysfs

PROXY_UNITS = ("/usr/lib/systemd/system", "/lib/systemd/system", "/etc/systemd/system")
PROXY_BINARIES = ("/usr/libexec/iio-sensor-proxy", "/usr/lib/iio-sensor-proxy", "/usr/lib/iio-sensor-proxy/iio-sensor-proxy",
                  "/usr/sbin/iio-sensor-proxy", "/usr/bin/iio-sensor-proxy")


def _iio_devices() -> list[dict]:
    out = []
    for d in sysfs.glob("/sys/bus/iio/devices/iio:device*"):
        name = (sysfs.read(d / "name", "") or "").strip()
        files = {p.name for p in sysfs.glob(str(d) + "/*")}
        out.append({"id": d.name, "name": name, "files": files})
    return out


def accelerometers() -> list[str]:
    """IIO devices that report acceleration (what screen rotation is derived from)."""
    return [d["name"] or d["id"] for d in _iio_devices()
            if "accel" in d["name"].lower() or any(f.startswith("in_accel_") for f in d["files"])]


def light_sensors() -> list[str]:
    return [d["name"] or d["id"] for d in _iio_devices()
            if d["name"].lower() in ("als", "ambient light") or "als" in d["name"].lower().split("_")
            or any(f.startswith("in_illuminance") for f in d["files"])]


def tablet_mode_switch() -> str | None:
    """Name of an input device that reports tablet mode, if the kernel has one for this model."""
    for block in (sysfs.read("/proc/bus/input/devices", "") or "").split("\n\n"):
        m = re.search(r'N: Name="(.*?[Tt]ablet [Mm]ode.*?)"', block)
        if m:
            return m.group(1)
    return None


def proxy_installed() -> bool:
    return sysfs.have("iio-sensor-proxy") or any(sysfs.p(p).exists() for p in PROXY_BINARIES) or \
        any(sysfs.p(f"{u}/iio-sensor-proxy.service").exists() for u in PROXY_UNITS)


def state() -> dict:
    accel = accelerometers()
    return {"accelerometer": accel, "light": light_sensors(), "tablet_switch": tablet_mode_switch(),
            "proxy_installed": proxy_installed(),
            "can_rotate": bool(accel)}
