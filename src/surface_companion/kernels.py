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


KEEP_PER_FLAVOUR = 2          # the newest two of each kind stay: one to run and one to go back to
_PKG_PREFIXES = ("linux-image-", "linux-image-unsigned-", "linux-headers-", "linux-modules-", "linux-modules-extra-",
                 "linux-tools-", "linux-buildinfo-", "linux-cloud-tools-")


def _flavour(release: str) -> str:
    m = re.search(r"[A-Za-z]+$", release)
    return m.group(0) if m else ""


def removable(rels: list[str] | None = None) -> list[str]:
    """Installed kernels that can go: not the running one, not the chosen one, not among the newest two of their kind."""
    rels = installed() if rels is None else rels
    run, pin = running(), pinned()
    keep = {run, pin}
    for fl in {_flavour(r) for r in rels}:
        keep.update([r for r in rels if _flavour(r) == fl][-KEEP_PER_FLAVOUR:])
    return [r for r in rels if r not in keep]


def _packages(release: str) -> list[str]:
    if not sysfs.have("dpkg-query"):
        return []
    out = sysfs.run(["dpkg-query", "-W", "-f=${Package} ${Status}\n"], timeout=60).stdout
    names = {ln.split()[0] for ln in out.splitlines() if ln.endswith("installed") and not ln.endswith("not-installed")}
    return sorted(n for n in names if any(n == pre + release for pre in _PKG_PREFIXES))


def remove(releases: list[str], log: Log) -> str:
    """Purge old kernels (Debian and Ubuntu). Refuses anything removable() would keep, and any plan that would take
    other packages with it."""
    if not sysfs.have("apt-get"):
        raise RuntimeError("Removing old kernels is only supported on Debian and Ubuntu.")
    allowed = set(removable())
    bad = [r for r in releases if r not in allowed]
    if bad or not releases:
        raise ValueError("Not removable (running, chosen, or one of the newest two): " + ", ".join(bad or ["nothing chosen"]))
    pkgs = [p for r in releases for p in _packages(r)]
    if not pkgs:
        raise RuntimeError("No packages for those kernels were found.")
    plan = sysfs.run(["apt-get", "-s", "purge", *pkgs], timeout=120).stdout
    extra = [ln.split()[1] for ln in plan.splitlines() if ln.startswith(("Remv ", "Purg ")) and ln.split()[1] not in pkgs]
    if extra:
        raise RuntimeError("That would also remove " + ", ".join(extra[:6]) + "; do it by hand instead.")
    sh(["apt-get", "-y", "purge", *pkgs], log, 900)
    return f"Removed {len(releases)} old kernel{'s' if len(releases) != 1 else ''}."


def state() -> dict:
    """What the Software page shows: the kernels, which one runs, which one is pinned, and what to go back to."""
    rels, run, pin = installed(), running(), pinned()
    surface = [r for r in rels if "surface" in r]
    newest = surface[-1] if surface else (rels[-1] if rels else "")
    older = [r for r in surface if _key(r) < _key(run)] if "surface" in run else []
    return {"kernels": [{"release": r, "running": r == run, "pinned": r == pin, "newest": r == newest,
                         "surface": "surface" in r} for r in reversed(rels)],
            "running": run, "pinned": pin, "newest": newest, "previous": older[-1] if older else "",
            "can_pin": can_pin(), "removable": removable(rels),
            "boots": pin or (newest if run and newest and _key(newest) > _key(run) and "surface" in run else run)}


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
