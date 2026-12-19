"""Choose which installed kernel starts, so a bad kernel update can be rolled back.

The linux-surface repository keeps older kernels installed next to the newest one, and GRUB starts the newest
unless told otherwise. Pinning writes a small GRUB setting that names one kernel; new kernels still install but
no longer become the one that starts. Removing the pin goes back to "newest".
"""
from __future__ import annotations

import re

from . import sysfs
from .fixes import bootloader
from .fixes.base import Log, is_managed, remove_managed, sh, write_managed

PIN_FILE = "/etc/default/grub.d/61-surface-companion-pinned-kernel.cfg"
_RELEASE = re.compile(r"[0-9][A-Za-z0-9.+~_-]*")


def _key(release: str) -> tuple:
    """Sort order for kernel release strings: 7.3.9-2-surface after 7.3.9-1-surface and after 7.3.10-1-surface."""
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in re.findall(r"\d+|[A-Za-z]+", release))


def running() -> str:
    return (sysfs.read("/proc/sys/kernel/osrelease", "") or "").strip()


def pinned() -> str:
    """The kernel this app pinned, or ''."""
    if not is_managed(PIN_FILE):
        return ""
    m = re.search(r"^GRUB_TOP_LEVEL=/boot/vmlinuz-(\S+)$", sysfs.read(PIN_FILE, "") or "", re.M)
    return m.group(1) if m else ""


def installed() -> list[str]:
    """Release strings of the kernels that can be started, oldest first."""
    found = []
    for f in sysfs.glob("/boot/vmlinuz-*"):
        rel = f.name[len("vmlinuz-"):]
        if rel.endswith(".old") or not _RELEASE.fullmatch(rel):
            continue
        if sysfs.p(f"/boot/initrd.img-{rel}").exists() or sysfs.p(f"/boot/initramfs-{rel}.img").exists():
            found.append(rel)
    return sorted(set(found), key=_key)


def can_pin() -> bool:
    return bootloader.method() == "grub-dropin" and "GRUB_TOP_LEVEL" in (sysfs.read("/etc/grub.d/10_linux", "") or "")


def state() -> dict:
    """What the Software page shows: the kernels, which one runs, which one is pinned, and what to go back to."""
    rels, run, pin = installed(), running(), pinned()
    surface = [r for r in rels if "surface" in r]
    newest = surface[-1] if surface else (rels[-1] if rels else "")
    older = [r for r in surface if _key(r) < _key(run)] if "surface" in run else []
    return {"kernels": [{"release": r, "running": r == run, "pinned": r == pin, "newest": r == newest,
                         "surface": "surface" in r} for r in reversed(rels)],
            "running": run, "pinned": pin, "newest": newest, "previous": older[-1] if older else "",
            "can_pin": can_pin()}


def pin(release: str, log: Log) -> str:
    """Make GRUB start `release` from now on."""
    if not _RELEASE.fullmatch(str(release)) or release not in installed():
        raise ValueError(f"Kernel {release!r} is not installed.")
    if not can_pin():
        raise RuntimeError("Choosing the starting kernel is only supported with GRUB on Debian and Ubuntu. "
                           "Pick the older kernel from the boot menu (Advanced options) instead.")
    write_managed(PIN_FILE, f"GRUB_TOP_LEVEL=/boot/vmlinuz-{release}\n")
    log(f"wrote {PIN_FILE}")
    try:
        sh(["update-grub"], log)
    except RuntimeError:
        remove_managed(PIN_FILE)
        raise
    return f"{release} will start from now on. Restart to use it."


def unpin(log: Log) -> str:
    if not pinned():
        return "No kernel was chosen."
    remove_managed(PIN_FILE)
    sh(["update-grub"], log)
    return "The newest kernel will start. Restart to use it."
