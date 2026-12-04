"""Camera drivers and userspace stack."""
from __future__ import annotations

import re

from .. import sysfs

# Source: linux-surface wiki, Camera-Support. Matched by model prefix, longest first.
ISP = [
    ("Surface Go 4", "IPU6", "partial"), ("Surface Go", "IPU3", "ok"),
    ("Surface Pro 7+", "IPU6", "partial"), ("Surface Pro 7", "IPU4", "none"),
    ("Surface Pro 8", "IPU6", "partial"), ("Surface Pro 9", "IPU6", "partial"),
    ("Surface Pro 10", "IPU6", "none"), ("Surface Pro 11", "IPU7", "none"),
    ("Surface Pro 4", "IPU3", "ok"), ("Surface Pro 5", "IPU3", "ok"), ("Surface Pro 6", "IPU3", "ok"),
    ("Surface Pro (5th Gen)", "IPU3", "ok"),
    ("Surface Book 3", "IPU4", "none"), ("Surface Book", "IPU3", "ok"),
    ("Surface Laptop Studio", "UVC", "ok"), ("Surface Laptop Go", "UVC", "ok"),
    ("Surface Laptop 4", "UVC", "ok"), ("Surface Laptop 5", "UVC", "ok"),
    ("Surface Laptop 3", "UVC / IPU4", "ok"),
    ("Surface Laptop 2", "IPU3", "partial"), ("Surface Laptop", "IPU3", "partial"),
]
MODULES = ["ipu3_cio2", "ipu3_imgu", "intel_ipu6", "intel_ipu6_isys", "ov5693", "ov8865", "ov7251",
           "ov13858", "ov9734", "dw9719", "uvcvideo", "int3472_discrete", "int3472_tps68470"]
FW = ["/lib/firmware/intel/ipu3-fw.bin", "/lib/firmware/intel/ipu3-fw.bin.zst", "/lib/firmware/intel/ipu3-fw.bin.xz",
      "/usr/lib/firmware/intel/ipu3-fw.bin", "/usr/lib/firmware/intel/ipu3-fw.bin.zst"]


# Surface Book 2 comes in two sizes with the same DMI product name; Microsoft's SKU reference
# (learn.microsoft.com/surface/surface-system-sku-reference) tells them apart. The wiki's camera table has a row for
# the 13" only, so the 15" is reported as unconfirmed.
BOOK2_SIZES = {"Surface_Book_1832": "13.5", "Surface_Book_1793": "15"}
# The wiki's camera table lists the IR camera (OV7251) as unsupported on every Surface Book it covers.
BOOK_IR_UNSUPPORTED = ("Surface Book", "Surface Book 2", "Surface Book 3")


def libcamera_cameras() -> list[dict]:
    """Cameras libcamera can see, from `cam --list`: [{"id": "\\_SB_.PCI0.I2C2.CAMF", "label": "Internal front camera"}].

    The id (the text in parentheses) is what gstreamer's libcamerasrc calls `camera-name`.
    """
    if not sysfs.have("cam"):
        return []
    out = []
    for ln in sysfs.run(["cam", "--list"], timeout=15).stdout.splitlines():
        m = re.match(r"^\s*\d+:\s*(.*\S)\s+\((.+)\)\s*$", ln)
        if m:
            out.append({"id": m.group(2), "label": m.group(1)})
    return out


def libcamera_installed() -> bool:
    return sysfs.have("cam") or any(sysfs.glob("/usr/lib/*/libcamera.so*")) or any(sysfs.glob("/usr/lib64/libcamera.so*"))


def pipewire_libcamera_installed() -> bool:
    return any(sysfs.glob("/usr/lib/*/spa-0.2/libcamera/*")) or any(sysfs.glob("/usr/lib64/spa-0.2/libcamera/*"))


def video_group_exists() -> bool:
    return any(ln.split(":")[0] == "video" for ln in (sysfs.read("/etc/group", "") or "").splitlines())


def video_group(users: list[str] | None) -> dict:
    """Is the desktop user in the `video` group? `users` are the people logged in at the machine (never root).

    Only a single logged-in person is treated as "the desktop user"; with none or several we can't tell which one
    is meant, so `user` and `in_group` are None rather than a guess.
    """
    users = [u for u in (users or []) if u and u != "root"]
    user = users[0] if len(users) == 1 else None
    gid, members = None, set()
    for ln in (sysfs.read("/etc/group", "") or "").splitlines():
        f = ln.split(":")
        if len(f) >= 4 and f[0] == "video":
            gid, members = f[2], {m for m in f[3].split(",") if m}
    in_group = None
    if user is not None and gid is not None:
        primary = next((ln.split(":")[3] for ln in (sysfs.read("/etc/passwd", "") or "").splitlines()
                        if ln.split(":")[0] == user and len(ln.split(":")) > 3), None)
        in_group = user in members or primary == gid
    return {"user": user, "users": users, "exists": gid is not None, "in_group": in_group}


def book_details(model: str, sku: str = "") -> dict:
    """Extra camera facts for the Surface Book family: {"size", "status", "ir_supported", "note"}; {} for other models."""
    m = (model or "").strip()
    if m not in BOOK_IR_UNSUPPORTED:
        return {}
    out = {"ir_supported": False, "size": None, "status": None, "note": ""}
    if m == "Surface Book 2":
        size = BOOK2_SIZES.get(sku or "")
        out["size"] = size
        if size == "13.5":
            out["status"] = "ok"
        elif size == "15":
            out["status"] = "unconfirmed"
            out["note"] = "The linux-surface wiki confirms the camera on the 13\" Surface Book 2 only; the 15\" is unconfirmed."
        else:
            out["status"] = "unconfirmed"
            out["note"] = ("The linux-surface wiki confirms the 13\" Surface Book 2 only, and this device's size couldn't be "
                           "read, so the camera is unconfirmed.")
    return out


def lookup(model: str) -> tuple[str, str]:
    for prefix, isp, status in sorted(ISP, key=lambda t: -len(t[0])):
        if model.startswith(prefix):
            return isp, status
    return "unknown", "unknown"


def state(model: str = "", sku: str = "", users: list[str] | None = None) -> dict:
    loaded = set()
    for ln in (sysfs.read("/proc/modules", "") or "").splitlines():
        loaded.add(ln.split()[0])
    nodes = []
    for d in sysfs.glob("/sys/class/video4linux/video*"):
        nodes.append({"node": d.name, "name": sysfs.read(d / "name", d.name)})
    isp, status = lookup(model)
    book = book_details(model, sku)
    status = book.get("status") or status
    vg = video_group(users)
    return {
        "desktop_user": vg["user"],
        "user_in_video_group": vg["in_group"],            # True / False, None when we can't tell whose session this is
        "isp": isp,
        "wiki_status": status,
        "ir_supported": book.get("ir_supported"),          # False = the wiki lists the IR camera as unsupported; None = not covered
        "size_inch": book.get("size"),
        "note": book.get("note", ""),
        "modules": sorted(m for m in MODULES if m in loaded),
        "video_nodes": nodes,
        "ipu3_firmware": any(sysfs.p(f).exists() for f in FW),
        "libcamera": libcamera_installed(),
        "pipewire_libcamera": pipewire_libcamera_installed(),
    }
