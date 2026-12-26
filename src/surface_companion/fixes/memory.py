"""Memory: compressed swap in RAM (zram), a small overflow swap file, and an optional swap file sized for hibernation.

zram is set up with zram-generator, which Fedora uses by default and Debian, Ubuntu and Arch package. Its size
depends on how much memory the device has:

    up to 8 GB    zram = all of RAM        (these devices run out of memory first)
    8 to 16 GB    zram = half of RAM
    16 GB and up  zram = a quarter of RAM, at most 8 GB

with zstd compression, swap priority 100, vm.swappiness=180 and vm.page-cluster=0 (zram is far faster than a disk,
so the kernel should prefer it and read single pages). A system that already has zram, set up by anyone, is left
alone. When there is no disk swap at all, a small /swapfile is added behind zram so a burst that fills zram doesn't
kill programs.

Hibernation needs a disk swap at least as large as RAM plus the resume= and resume_offset= kernel arguments and an
initramfs that resumes. That is a separate, optional fix.
"""
from __future__ import annotations

import math
import re

from .. import sysfs
from ..hw.ram import guard as running_guard
from . import bootloader
from .base import MARK, Ctx, Log, is_managed, remove_managed, sh, write_managed

GiB = 1024 ** 3
ZRAM_CONF = "/etc/systemd/zram-generator.conf"
SYSCTL_CONF = "/etc/sysctl.d/99-surface-companion-zram.conf"
SWAPFILE = "/swapfile"
HIBERNATE_FILE = "/swapfile-hibernate"
FSTAB = "/etc/fstab"
RESUME_TOOLS = "/etc/initramfs-tools/conf.d/surface-companion-resume"
RESUME_DRACUT = "/etc/dracut.conf.d/50-surface-companion-resume.conf"
DEFAULT_SWAPPINESS, DEFAULT_PAGE_CLUSTER = 60, 3
GENERATOR_DIRS = ("/usr/lib/systemd/system-generators", "/lib/systemd/system-generators")
ZRAM_PACKAGE = {"debian": "systemd-zram-generator", "fedora": "zram-generator", "arch": "zram-generator"}
SWAP_FS = ("ext4", "xfs", "btrfs")


# ------------------------------------------------------------------ facts

def ram_bytes() -> int:
    m = re.search(r"^MemTotal:\s+(\d+)\s+kB", sysfs.read("/proc/meminfo", "") or "", re.M)
    return int(m.group(1)) * 1024 if m else 0


def tier(ram: int) -> dict:
    """zram size for this much memory. Thresholds sit between marketing sizes and what MemTotal reports
    (an 8 GB device shows about 7.6 GiB, a 16 GB device about 15.3 GiB)."""
    if ram < 9 * GiB:
        return {"label": "up to 8 GB", "expr": "ram", "bytes": ram}
    if ram < 14 * GiB:
        return {"label": "8 to 16 GB", "expr": "ram / 2", "bytes": ram // 2}
    return {"label": "16 GB and up", "expr": "min(ram / 4, 8192)", "bytes": min(ram // 4, 8 * GiB)}


def swaps() -> list[dict]:
    out = []
    for ln in (sysfs.read("/proc/swaps", "") or "").splitlines()[1:]:
        f = ln.split()
        if len(f) >= 5:
            out.append({"name": f[0], "type": f[1], "kb": int(f[2]), "prio": int(f[4])})
    return out


def zram_active() -> bool:
    return any(s["name"].startswith("/dev/zram") for s in swaps())


def disk_swap() -> list[dict]:
    return [s for s in swaps() if not s["name"].startswith("/dev/zram")]


def zram_tools_active() -> bool:
    """Debian's older zram-tools (zramswap.service) manages zram its own way."""
    return sysfs.run(["systemctl", "is-enabled", "zramswap.service"]).stdout.strip() == "enabled"


def root_fs() -> tuple[str, str]:
    out = sysfs.run(["findmnt", "-no", "FSTYPE,UUID", "-T", "/"]).stdout.split()
    return (out[0], out[1]) if len(out) >= 2 else ("", "")


def free_bytes(path: str = "/") -> int:
    out = sysfs.run(["df", "--output=avail", "-B1", path]).stdout.split()
    return int(out[-1]) if out and out[-1].isdigit() else 0


def hibernation_allowed() -> bool:
    return "disk" in (sysfs.read("/sys/power/state", "") or "").split()


def lockdown() -> str:
    m = re.search(r"\[(\w+)\]", sysfs.read("/sys/kernel/security/lockdown", "") or "")
    return m.group(1) if m else "none"


# ------------------------------------------------------------------ fstab lines (one marker line above each of ours)

def _fstab_line(path: str, prio: int) -> str:
    return f"{path} none swap defaults,pri={prio} 0 0"


def _fstab_add(path: str, prio: int) -> None:
    txt = sysfs.read(FSTAB, "") or ""
    if re.search(rf"^\s*{re.escape(path)}\s", txt, re.M):
        return
    sysfs.p(FSTAB).write_text(txt + ("" if not txt or txt.endswith("\n") else "\n") + MARK + _fstab_line(path, prio) + "\n")


def _fstab_remove(path: str) -> None:
    lines = (sysfs.read(FSTAB, "") or "").splitlines()
    out, skip = [], False
    for i, ln in enumerate(lines):
        if ln.strip() == MARK.strip() and i + 1 < len(lines) and lines[i + 1].split()[:1] == [path]:
            skip = True
            continue
        if skip:
            skip = False
            continue
        out.append(ln)
    sysfs.p(FSTAB).write_text("\n".join(out) + ("\n" if out else ""))


def _ours_in_fstab(path: str) -> bool:
    lines = (sysfs.read(FSTAB, "") or "").splitlines()
    return any(ln.strip() == MARK.strip() and i + 1 < len(lines) and lines[i + 1].split()[:1] == [path]
               for i, ln in enumerate(lines))


def _make_swapfile(path: str, size: int, fs: str, log: Log, prio: int) -> None:
    gib = max(1, math.ceil(size / GiB))
    if fs == "btrfs":
        sh(["btrfs", "filesystem", "mkswapfile", "--size", f"{gib}g", path], log, 900)
    else:
        if fs == "xfs":                                   # fallocate'd files can be refused as swap on XFS
            sh(["dd", "if=/dev/zero", f"of={path}", "bs=1M", f"count={gib * 1024}", "status=none"], log, 1800)
        else:
            sh(["fallocate", "-l", f"{gib}G", path], log, 300)
        sh(["chmod", "600", path], log)
        sh(["mkswap", path], log)
    _fstab_add(path, prio)
    sh(["swapon", f"--priority={prio}", path], log)


def _drop_swapfile(path: str, log: Log) -> None:
    if any(s["name"] == path for s in swaps()):
        sh(["swapoff", path], log, 600)
    _fstab_remove(path)
    if sysfs.p(path).exists():
        sysfs.p(path).unlink()
        log(f"removed {path}")


# ------------------------------------------------------------------ zram fix

def zram_applies(c: Ctx) -> bool:
    return c.distro.family in ZRAM_PACKAGE and (sysfs.run(["modinfo", "-F", "name", "zram"]).stdout.strip() == "zram")


def zram_detect(c: Ctx) -> str:
    if zram_active() or zram_tools_active() or sysfs.p(ZRAM_CONF).exists():
        return "applied"                                  # set up already, by us or anyone else
    return "available"


def overflow_size(ram: int) -> int:
    return 4 * GiB if ram < 9 * GiB else 2 * GiB


def zram_note(c: Ctx) -> str:
    ram = ram_bytes()
    if not ram:
        return ""
    t = tier(ram)
    bits = [f"This device has {ram / GiB:.1f} GiB of memory ({t['label']}), so zram would be "
            f"{t['bytes'] / GiB:.1f} GiB."]
    if zram_detect(c) == "applied" and not is_managed(ZRAM_CONF):
        bits = ["zram is already set up on this system and is left as it is."]
    elif not disk_swap():
        bits.append(f"There is no disk swap, so a {overflow_size(ram) // GiB} GiB {SWAPFILE} is added behind it.")
    return " ".join(bits)


def zram_apply(c: Ctx, log: Log) -> None:
    if zram_detect(c) == "applied":
        log("zram is already set up; nothing to change")
        return
    ram = ram_bytes()
    t = tier(ram)
    pkg = ZRAM_PACKAGE.get(c.distro.family)
    if not pkg:
        raise RuntimeError("This app can't set up zram on this distribution")
    if not any(sysfs.p(d + "/zram-generator").exists() for d in GENERATOR_DIRS):
        argv = {"debian": ["apt-get", "install", "-y", pkg], "fedora": ["dnf", "install", "-y", pkg],
                "arch": ["pacman", "-S", "--needed", "--noconfirm", pkg]}[c.distro.family]
        sh(argv, log, 900)
    log(f"{ram / GiB:.1f} GiB of memory ({t['label']}): zram-size = {t['expr']}")
    write_managed(ZRAM_CONF, f"[zram0]\nzram-size = {t['expr']}\ncompression-algorithm = zstd\nswap-priority = 100\n")
    write_managed(SYSCTL_CONF, "vm.swappiness = 180\nvm.page-cluster = 0\n")
    made_swapfile = False
    try:
        sh(["systemctl", "daemon-reload"], log)
        sh(["systemctl", "start", "systemd-zram-setup@zram0.service"], log)
        sh(["sysctl", "-p", SYSCTL_CONF], log)
        if not disk_swap() and not sysfs.p(SWAPFILE).exists():
            fs, _ = root_fs()
            size = overflow_size(ram)
            if fs not in ("ext4", "xfs"):
                log(f"no overflow swap file: the root filesystem is {fs or 'unknown'} (only ext4 and xfs are handled)")
            elif free_bytes("/") < size + 10 * GiB:
                log("no overflow swap file: less than 10 GiB would be left free on /")
            else:
                _make_swapfile(SWAPFILE, size, fs, log, prio=-2)
                made_swapfile = True
    except Exception:
        log("Something failed; undoing the zram changes.")
        if made_swapfile:
            _drop_swapfile(SWAPFILE, log)
        _zram_undo(log)
        raise


def _zram_undo(log: Log) -> None:
    sysfs.run(["systemctl", "stop", "systemd-zram-setup@zram0.service"], timeout=60)
    remove_managed(ZRAM_CONF)
    remove_managed(SYSCTL_CONF)
    sysfs.run(["systemctl", "daemon-reload"], timeout=60)
    sysfs.run(["sysctl", "-w", f"vm.swappiness={DEFAULT_SWAPPINESS}", f"vm.page-cluster={DEFAULT_PAGE_CLUSTER}"])


def zram_revert(c: Ctx, log: Log) -> None:
    if sysfs.p(ZRAM_CONF).exists() and not is_managed(ZRAM_CONF):
        raise RuntimeError(f"zram on this system is set up by {ZRAM_CONF}, which this app didn't write; "
                           "change or remove it there")
    if _ours_in_fstab(SWAPFILE):
        _drop_swapfile(SWAPFILE, log)
    _zram_undo(log)
    log("zram removed; the zram-generator package is left installed")


# ------------------------------------------------------------------ closing a program before the computer freezes

GUARD_MARK = "/etc/systemd/system/earlyoom.service.d/surface-companion.conf"       # says this app switched it on


def guard_applies(c: Ctx) -> bool:
    return c.distro.family in ZRAM_PACKAGE


def guard_detect(c: Ctx) -> str:
    return "applied" if running_guard() else "available"


def guard_note(c: Ctx) -> str:
    running = running_guard()
    return f"{running} is already doing this here." if running and not is_managed(GUARD_MARK) else ""


def guard_apply(c: Ctx, log: Log) -> None:
    if running_guard():
        log("Something is already doing this; nothing to change")
        return
    if not sysfs.have("earlyoom"):
        argv = {"debian": ["apt-get", "install", "-y", "earlyoom"], "fedora": ["dnf", "install", "-y", "earlyoom"],
                "arch": ["pacman", "-S", "--needed", "--noconfirm", "earlyoom"]}[c.distro.family]
        sh(argv, log, 900)
    write_managed(GUARD_MARK, "[Service]\n")
    sh(["systemctl", "daemon-reload"], log)
    sh(["systemctl", "enable", "--now", "earlyoom"], log)


def guard_revert(c: Ctx, log: Log) -> None:
    if not is_managed(GUARD_MARK):
        raise RuntimeError("This app didn't switch this on, so it leaves it alone")
    sh(["systemctl", "disable", "--now", "earlyoom"], log)
    remove_managed(GUARD_MARK)
    sysfs.run(["systemctl", "daemon-reload"], timeout=60)


# ------------------------------------------------------------------ hibernation swap fix

def _resume_args() -> list[str]:
    return [a for a in (sysfs.read("/proc/cmdline", "") or "").split() if a.startswith(("resume=", "resume_offset="))]


def hibernate_detect(c: Ctx) -> str:
    """Applied when there is a disk swap about as large as RAM (ours or anyone's) and the kernel is told where to
    resume from, on this boot or in the bootloader configuration for the next one."""
    ours = _ours_in_fstab(HIBERNATE_FILE) and sysfs.p(HIBERNATE_FILE).exists()
    big = any(s["kb"] * 1024 >= ram_bytes() * 0.95 for s in disk_swap())
    _, uuid = root_fs()
    resume = bool(_resume_args()) or (bool(uuid) and bootloader.in_config(f"resume=UUID={uuid}"))
    return "applied" if (ours or big) and resume else "available"


def _offset(path: str, fs: str) -> str:
    if fs == "btrfs":
        out = sysfs.run(["btrfs", "inspect-internal", "map-swapfile", "-r", path]).stdout.strip()
        return out if out.isdigit() else ""
    out = sysfs.run(["filefrag", "-v", path]).stdout
    m = re.search(r"^\s*0:\s+0\.\.\s*\d+:\s+(\d+)\.\.", out, re.M)
    return m.group(1) if m else ""


def hibernate_note(c: Ctx) -> str:
    if lockdown() != "none":
        return ("Secure Boot has put the kernel in lockdown, which turns hibernation off. This fix can't help until "
                "Secure Boot is off.")
    if not hibernation_allowed():
        return "This kernel doesn't offer hibernation (\"disk\" is missing from /sys/power/state)."
    return (f"Creates a {math.ceil(ram_bytes() / GiB)} GiB {HIBERNATE_FILE} and points the kernel at it. Needs that much "
            "free disk space plus 10 GiB.")


def hibernate_applies(c: Ctx) -> bool:
    return bootloader.can_manage() and c.distro.initramfs in ("initramfs-tools", "dracut", "mkinitcpio")


def _initramfs_resume(c: Ctx, uuid: str, log: Log) -> None:
    from .catalog import _rebuild_initramfs
    kind = c.distro.initramfs
    if kind == "initramfs-tools":
        write_managed(RESUME_TOOLS, f"RESUME=UUID={uuid}\n")
    elif kind == "dracut":
        write_managed(RESUME_DRACUT, 'add_dracutmodules+=" resume "\n')
    elif kind == "mkinitcpio":
        hooks = sysfs.read("/etc/mkinitcpio.conf", "") or ""
        if not re.search(r"^HOOKS=\(.*\b(resume|systemd)\b", hooks, re.M):
            raise RuntimeError("mkinitcpio's HOOKS has neither 'resume' nor 'systemd'. Add 'resume' after "
                               "'filesystems' in /etc/mkinitcpio.conf, then apply this again.")
    _rebuild_initramfs(c, kind, log)


def hibernate_apply(c: Ctx, log: Log) -> None:
    if lockdown() != "none":
        raise RuntimeError("Secure Boot has the kernel in lockdown, which turns hibernation off. Turn Secure Boot "
                           "off first, or keep using sleep.")
    if not hibernation_allowed():
        raise RuntimeError("This kernel doesn't offer hibernation")
    fs, uuid = root_fs()
    if fs not in SWAP_FS or not uuid:
        raise RuntimeError(f"Can't place a hibernation swap file on a {fs or 'unknown'} root filesystem")
    if sysfs.p(HIBERNATE_FILE).exists() and not _ours_in_fstab(HIBERNATE_FILE):
        raise RuntimeError(f"{HIBERNATE_FILE} already exists and wasn't made by this app")
    size = math.ceil(ram_bytes() / GiB) * GiB
    if free_bytes("/") < size + 10 * GiB:
        raise RuntimeError(f"Not enough free space on /: need {size // GiB + 10} GiB")
    args: list[str] = []
    try:
        if not sysfs.p(HIBERNATE_FILE).exists():
            _make_swapfile(HIBERNATE_FILE, size, fs, log, prio=-3)
        off = _offset(HIBERNATE_FILE, fs)
        if not off:
            raise RuntimeError("Couldn't find where the swap file starts on disk (resume_offset)")
        for a in (f"resume=UUID={uuid}", f"resume_offset={off}"):
            bootloader.add(a, log)
            args.append(a)
        _initramfs_resume(c, uuid, log)
    except Exception:
        log("Something failed; undoing the hibernation changes.")
        for a in args:
            try:
                bootloader.remove(a, log)
            except Exception:  # noqa: BLE001
                pass
        remove_managed(RESUME_TOOLS)
        remove_managed(RESUME_DRACUT)
        if _ours_in_fstab(HIBERNATE_FILE):
            _drop_swapfile(HIBERNATE_FILE, log)
        raise
    log("Restart, then try Hibernate now on the Power & Sleep page.")


def hibernate_revert(c: Ctx, log: Log) -> None:
    from .catalog import _rebuild_initramfs
    fs, uuid = root_fs()
    off = _offset(HIBERNATE_FILE, fs) if sysfs.p(HIBERNATE_FILE).exists() else ""
    for a in ([f"resume=UUID={uuid}"] if uuid else []) + ([f"resume_offset={off}"] if off else []):
        bootloader.remove(a, log)
    had = is_managed(RESUME_TOOLS) or is_managed(RESUME_DRACUT)
    remove_managed(RESUME_TOOLS)
    remove_managed(RESUME_DRACUT)
    if _ours_in_fstab(HIBERNATE_FILE):
        _drop_swapfile(HIBERNATE_FILE, log)
    if had:
        _rebuild_initramfs(c, c.distro.initramfs, log)
