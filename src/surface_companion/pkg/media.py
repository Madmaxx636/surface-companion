"""Write an installer ISO to a USB stick.

This erases the stick, so it is deliberately strict, and every check is made again inside the privileged service
(never trusting what the window said):

- only a whole USB disk (lsblk says TRAN=usb, TYPE=disk) can be a target; internal drives, loop devices and
  anything that isn't plainly a USB stick are refused;
- a disk with any partition mounted at a system location (/, /boot, /home, ...) or used as swap is refused;
- the file has to be a real ISO 9660 image (checked by its magic bytes), not just any file;
- the caller has to repeat the exact device path to confirm it;
- the device is opened exclusively, so nothing that is using it can be overwritten underneath;
- afterwards what was written is read back and compared with the ISO.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Callable

from .. import sysfs

Log = Callable[[str], None]
CHUNK = 4 * 1024 * 1024
CRITICAL_MOUNTS = ("/", "/boot", "/boot/efi", "/efi", "/home", "/usr", "/var", "/etc", "/opt", "/srv", "/root", "/nix")
ISO_MAGIC_OFFSET, ISO_MAGIC = 0x8001, b"CD001"
MAX_DRIVE = 1024 * 1024 ** 3 * 2             # 2 TiB: bigger than any USB stick; likely something else
LSBLK_COLUMNS = "NAME,PATH,SIZE,RM,TRAN,TYPE,MODEL,VENDOR,RO"


class MediaError(Exception):
    pass


def _lsblk() -> list[dict]:
    r = None
    for tail in ("MOUNTPOINTS", "MOUNTPOINT"):                 # older util-linux has only the single-mountpoint column
        r = sysfs.run(["lsblk", "-J", "-b", "-o", f"{LSBLK_COLUMNS},{tail}"], timeout=20)
        if r.returncode == 0:
            break
    try:
        return json.loads(r.stdout).get("blockdevices", [])
    except (ValueError, AttributeError) as e:
        raise MediaError("Could not read the list of drives (lsblk)") from e


def _mounts(node: dict) -> list[str]:
    own = node.get("mountpoints")
    if own is None and node.get("mountpoint"):
        own = [node["mountpoint"]]
    out = [m for m in (own or []) if m]
    for c in node.get("children") or []:
        out += _mounts(c)
    return out


def _partitions(node: dict) -> list[dict]:
    out = []
    for c in node.get("children") or []:
        out.append(c)
        out += _partitions(c)
    return out


def _truthy(v) -> bool:
    return v in (True, 1, "1", "true")


def describe(node: dict) -> dict:
    """What the window shows for one disk, and whether it may be written."""
    mounts = _mounts(node)
    reasons = []
    if node.get("type") != "disk":
        reasons.append("not a whole disk")
    if (node.get("tran") or "").lower() != "usb":
        reasons.append("not a USB drive")
    if _truthy(node.get("ro")):
        reasons.append("read-only")
    size = int(node.get("size") or 0)
    if not size or size > MAX_DRIVE:
        reasons.append("unusual size")
    bad = [m for m in mounts if m in CRITICAL_MOUNTS or m.startswith(("/usr/", "/var/", "/boot/", "/etc/")) or m == "[SWAP]"]
    if bad:
        reasons.append("in use by the system (" + ", ".join(sorted(set(bad))) + ")")
    name = " ".join(x for x in ((node.get("vendor") or "").strip(), (node.get("model") or "").strip()) if x) or "USB drive"
    return {"path": node.get("path") or "/dev/" + str(node.get("name")), "name": name, "size": size, "mounts": mounts,
            "eligible": not reasons, "reasons": reasons}


def usb_drives(nodes: list[dict] | None = None) -> list[dict]:
    """Every USB disk, with whether it can be written and why not."""
    nodes = _lsblk() if nodes is None else nodes
    return [describe(n) for n in nodes if n.get("type") == "disk" and (n.get("tran") or "").lower() == "usb"]


def check_iso(path: str) -> Path:
    p = Path(os.path.realpath(path))
    if str(p).startswith(("/proc/", "/sys/", "/dev/")):
        raise MediaError("That isn't an installer image file.")
    if not p.is_file():
        raise MediaError(f"{path} is not a file.")
    size = p.stat().st_size
    if size < 1024 * 1024:
        raise MediaError("That file is too small to be an installer image.")
    with open(p, "rb") as f:
        f.seek(ISO_MAGIC_OFFSET)
        if f.read(len(ISO_MAGIC)) != ISO_MAGIC:
            raise MediaError("That file isn't an ISO 9660 installer image, so it won't be written to a drive.")
    return p


def sha256_of(path: Path, log: Log | None = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _open_device(path: str) -> int:
    """Exclusive, so a mounted or otherwise busy device is refused by the kernel instead of overwritten."""
    return os.open(path, os.O_WRONLY | os.O_EXCL)


def _open_device_ro(path: str) -> int:
    return os.open(path, os.O_RDONLY)


def write_iso(iso: str, device: str, confirm: str, log: Log, *, expected_sha256: str | None = None,
              nodes: list[dict] | None = None, unmount=None, verify: bool = True) -> dict:
    """Write `iso` to the USB disk `device`. `confirm` must equal `device` exactly."""
    if confirm != device:
        raise MediaError("The confirmation doesn't match the drive. Nothing was written.")
    nodes = _lsblk() if nodes is None else nodes
    node = next((n for n in nodes if (n.get("path") or "/dev/" + str(n.get("name"))) == device), None)
    if node is None:
        raise MediaError(f"{device} is not a drive this app can see. Nothing was written.")
    info = describe(node)
    if not info["eligible"]:
        raise MediaError(f"{device} can't be used: {'; '.join(info['reasons'])}. Nothing was written.")
    p = check_iso(iso)
    size = p.stat().st_size
    if size > info["size"]:
        raise MediaError(f"The image ({size // 1024 ** 2} MiB) is larger than the drive ({info['size'] // 1024 ** 2} MiB).")
    log(f"image: {p.name}, {size // 1024 ** 2} MiB; drive: {info['name']} {device}, {info['size'] // 1024 ** 3} GiB")
    digest = sha256_of(p)
    log(f"image sha256: {digest}")
    if expected_sha256 and expected_sha256.strip().lower() != digest:
        raise MediaError("The image's checksum does not match the one you gave. It may be damaged or not the "
                         "image you meant. Nothing was written.")
    um = unmount or (lambda path: sysfs.run(["umount", path], timeout=60))
    for m in info["mounts"]:
        log(f"unmounting {m}")
        r = um(m)
        if getattr(r, "returncode", 0):
            raise MediaError(f"Could not unmount {m}. Close anything using it and try again. Nothing was written.")
    try:
        fd = _open_device(device)
    except OSError as e:
        raise MediaError(f"Could not open {device} exclusively ({e.strerror or e}). Nothing was written.") from e
    log(f"writing to {device} ... do not remove the drive")
    written, last = 0, -1
    try:
        with open(p, "rb") as src:
            while chunk := src.read(CHUNK):
                view = memoryview(chunk)
                while view:
                    n = os.write(fd, view)
                    view = view[n:]
                written += len(chunk)
                pct = written * 100 // size // 5 * 5
                if pct != last:
                    last = pct
                    log(f"{pct}%")
        os.fsync(fd)
    finally:
        os.close(fd)
    sysfs.run(["sync"], timeout=300)
    if verify:
        log("checking what was written ...")
        h, left = hashlib.sha256(), size
        rd = _open_device_ro(device)
        try:
            while left:
                chunk = os.read(rd, min(CHUNK, left))
                if not chunk:
                    break
                h.update(chunk)
                left -= len(chunk)
        finally:
            os.close(rd)
        if h.hexdigest() != digest:
            raise MediaError("What was read back from the drive does not match the image. The drive may be faulty; "
                             "try again or use another one.")
        log("verified: the drive matches the image")
    sysfs.run(["blockdev", "--rereadpt", device], timeout=30)
    return {"device": device, "bytes": written, "sha256": digest}
