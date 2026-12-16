"""Surface Book: clipboard detach (DTX) and the discrete GPU."""
from __future__ import annotations

import fcntl
import os
import struct

from .. import sysfs

DTX = "/dev/surface/dtx"
_MODES = {0: "tablet", 1: "laptop", 2: "studio"}
_LATCH = {0: "closed", 1: "opened"}


def _ioc(direction: int, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (0xA5 << 8) | nr


IOC_NONE, IOC_READ = 0, 2
LATCH_REQUEST = _ioc(IOC_NONE, 0x25, 0)
GET_DEVICE_MODE = _ioc(IOC_READ, 0x2A, 2)
GET_LATCH_STATUS = _ioc(IOC_READ, 0x2B, 2)
GET_BASE_INFO = _ioc(IOC_READ, 0x29, 4)


def _open(flags=os.O_RDWR):
    return os.open(sysfs.p(DTX), flags)


def _read_u16(fd, req) -> int:
    buf = bytearray(2)
    fcntl.ioctl(fd, req, buf, True)
    return struct.unpack("<H", buf)[0]


def dgpu() -> dict | None:
    for d in sysfs.glob("/sys/bus/pci/devices/*"):
        cls = sysfs.read(d / "class", "") or ""
        if sysfs.read(d / "vendor") == "0x10de" and cls.startswith("0x03"):
            drv = d / "driver"
            return {
                "address": d.name,
                "device_id": sysfs.read_int(d / "device"),        # PCI device id, e.g. 0x1c8d (Pascal) or 0x2191 (Turing)
                "driver": os.path.basename(os.path.realpath(sysfs.p(drv))) if sysfs.p(drv).exists() else None,
                "power_state": sysfs.read(d / "power_state"),
                "runtime_status": sysfs.read(d / "power/runtime_status"),
                "power_control": sysfs.read(d / "power/control"),
            }
    return None


def state() -> dict:
    if not sysfs.p(DTX).exists():
        return {"dtx": False, "dgpu": dgpu()}
    out = {"dtx": True, "dgpu": dgpu(), "mode": None, "latch": None, "base_attached": None}
    try:
        fd = _open(os.O_RDONLY)
        try:
            out["mode"] = _MODES.get(_read_u16(fd, GET_DEVICE_MODE))
            out["latch"] = _LATCH.get(_read_u16(fd, GET_LATCH_STATUS))
            buf = bytearray(4)
            fcntl.ioctl(fd, GET_BASE_INFO, buf, True)
            out["base_attached"] = struct.unpack("<HH", buf)[0] == 1   # SDTX_BASE_ATTACHED
        finally:
            os.close(fd)
    except OSError as e:
        out["error"] = str(e)
    return out


def _dgpu_render_nodes(address: str) -> set[str]:
    """/dev/dri/renderD* nodes that belong to the PCI device at `address`."""
    return {f"/dev/dri/{d.name}" for d in sysfs.glob(f"/sys/bus/pci/devices/{address}/drm/renderD*")}


def dgpu_users() -> list[dict]:
    """Processes that have the discrete GPU open: its render node or any /dev/nvidia* node.

    Reads /proc/<pid>/fd, so it only sees every process when run as root (the service does); processes it is not
    allowed to look into are skipped quietly. Each entry is {"pid", "comm", "node"}.
    """
    g = dgpu()
    if not g:
        return []
    wanted = _dgpu_render_nodes(g["address"])
    found = []
    for proc in sysfs.glob("/proc/[0-9]*"):
        try:
            fds = os.listdir(sysfs.p(proc / "fd"))
        except OSError:                                    # permission denied, or the process just exited
            continue
        for fd in sorted(fds, key=lambda n: (not n.isdigit(), int(n) if n.isdigit() else 0, n)):    # stable order
            try:
                target = os.readlink(sysfs.p(proc / "fd" / fd))
            except OSError:
                continue
            if target in wanted or target.startswith("/dev/nvidia"):
                found.append({"pid": int(proc.name), "comm": sysfs.read(proc / "comm", "?") or "?", "node": target})
                break
    return sorted(found, key=lambda u: u["pid"])


def detach(force: bool = False) -> None:
    """Ask the embedded controller to release the clipboard latch.

    Refuses while programs are using the discrete GPU (the GPU and touchscreen can break until a restart) unless
    `force` is set.
    """
    st = state()
    if st.get("mode") == "tablet":
        raise RuntimeError("The screen is already detached")
    if not force:
        users = dgpu_users()
        if users:
            names = ", ".join(f"{u['comm']} (pid {u['pid']})" for u in users[:8]) + (" and more" if len(users) > 8 else "")
            raise RuntimeError(f"The discrete GPU is in use by {names}. Close them first, or detach anyway.")
    fd = _open()
    try:
        fcntl.ioctl(fd, LATCH_REQUEST)
    finally:
        os.close(fd)


def dgpu_always_on() -> bool | None:
    """Whether the discrete GPU is kept powered; None when there is no GPU (base detached, or none)."""
    g = dgpu()
    if not g:
        return None
    control = sysfs.read(f"/sys/bus/pci/devices/{g['address']}/power/control")
    return None if control is None else control == "on"


def set_dgpu_power(always_on: bool) -> None:
    g = dgpu()
    if not g:
        raise RuntimeError("No discrete GPU found")
    sysfs.write(f"/sys/bus/pci/devices/{g['address']}/power/control", "on" if always_on else "auto")
