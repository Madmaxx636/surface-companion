"""Fixes the linux-surface Installation-and-Setup page recommends for every model (and the Surface Book detach daemon).

Each one detects its state from the system itself, so it counts as applied whoever set it up.
"""
from __future__ import annotations

import re

from .. import sysfs
from ..hw import pen as hwpen
from ..pkg import distro as dist
from .base import MARK, Ctx, Log, sh

WIKI_SETUP = "https://github.com/linux-surface/linux-surface/wiki/Installation-and-Setup"


def install_argv(family: str, pkgs: list[str]) -> list[str] | None:
    return {"debian": ["apt-get", "install", "-y", *pkgs],
            "fedora": ["dnf", "install", "-y", *pkgs],
            "arch": ["pacman", "-S", "--needed", "--noconfirm", *pkgs]}.get(family)


def _enabled(*args: str) -> bool:
    return sysfs.run(["systemctl", *args]).stdout.strip() in ("enabled", "static", "alias")


# ------------------------------------------------------------------ Fedora: keep booting the surface kernel

WATCHDOG_UNIT = "linux-surface-default-watchdog.path"
WATCHDOG_PKG = "kernel-surface-default-watchdog"


def watchdog_applies(c: Ctx) -> bool:
    return c.distro.family == "fedora" and not c.distro.immutable and \
        bool(sysfs.glob("/boot/vmlinuz-*surface*")) and sysfs.have("dnf")


def watchdog_detect(c: Ctx) -> str:
    return "applied" if _enabled("is-enabled", WATCHDOG_UNIT) else "available"


def watchdog_apply(c: Ctx, log: Log) -> None:
    if not dist.installed_version(c.distro, WATCHDOG_PKG):
        sh(["dnf", "install", "-y", WATCHDOG_PKG], log, 900)
    sh(["systemctl", "enable", "--now", WATCHDOG_UNIT], log)
    if sysfs.have("linux-surface-default-watchdog.py"):
        sh(["linux-surface-default-watchdog.py"], log, 120)        # make the next boot use the surface kernel now


def watchdog_revert(c: Ctx, log: Log) -> None:
    sh(["systemctl", "disable", "--now", WATCHDOG_UNIT], log)      # the package stays installed


# ------------------------------------------------------------------ dual boot: Windows keeps the hardware clock in local time

WINDOWS_LOADERS = ("/boot/efi/EFI/Microsoft/Boot/bootmgfw.efi", "/efi/EFI/Microsoft/Boot/bootmgfw.efi",
                   "/boot/EFI/Microsoft/Boot/bootmgfw.efi")


def windows_installed() -> bool:
    return any(sysfs.p(p).exists() for p in WINDOWS_LOADERS)


def rtc_detect(c: Ctx) -> str:
    v = sysfs.run(["timedatectl", "show", "-p", "LocalRTC", "--value"]).stdout.strip()
    return "applied" if v == "yes" else "available"


def rtc_apply(c: Ctx, log: Log) -> None:
    sh(["timedatectl", "set-local-rtc", "1"], log)
    sh(["hwclock", "--systohc", "--localtime"], log)


def rtc_revert(c: Ctx, log: Log) -> None:
    sh(["timedatectl", "set-local-rtc", "0"], log)


# ------------------------------------------------------------------ Firefox touch on X11

ENVIRONMENT = "/etc/environment"
XINPUT2 = "MOZ_USE_XINPUT2=1"
XINPUT2_RE = re.compile(r"^\s*MOZ_USE_XINPUT2\s*=")


def has_touchscreen() -> bool:
    return bool(hwpen.state()["touch_devices"])


def firefox_installed() -> bool:
    return sysfs.have("firefox") or sysfs.p("/usr/lib/firefox").exists() or sysfs.p("/usr/lib64/firefox").exists()


def _env_lines() -> list[str]:
    return (sysfs.read(ENVIRONMENT, "") or "").splitlines()


def _ours(lines: list[str]) -> list[int]:
    """Indexes of the two lines this app added: the mark and the setting right below it."""
    for i, ln in enumerate(lines[:-1]):
        if ln.strip() == MARK.strip() and lines[i + 1].strip() == XINPUT2:
            return [i, i + 1]
    return []


def xinput2_detect(c: Ctx) -> str:
    return "applied" if any(XINPUT2_RE.match(ln) for ln in _env_lines()) else "available"


def xinput2_apply(c: Ctx, log: Log) -> None:
    lines = _env_lines()
    if any(XINPUT2_RE.match(ln) for ln in lines):
        log("MOZ_USE_XINPUT2 is already set.")
        return
    p = sysfs.p(ENVIRONMENT)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines + [MARK.strip(), XINPUT2]) + "\n")
    log(f"Added {XINPUT2} to {ENVIRONMENT}. Log out and back in for it to take effect.")


def xinput2_revert(c: Ctx, log: Log) -> None:
    lines = _env_lines()
    ours = _ours(lines)
    if not ours:
        if any(XINPUT2_RE.match(ln) for ln in lines):
            raise RuntimeError(f"MOZ_USE_XINPUT2 in {ENVIRONMENT} was not added by this app; remove it there yourself")
        return
    keep = [ln for i, ln in enumerate(lines) if i not in ours]
    sysfs.p(ENVIRONMENT).write_text("\n".join(keep) + ("\n" if keep else ""))


# ------------------------------------------------------------------ base packages: CPU microcode and firmware

def base_packages(c: Ctx) -> list[str]:
    fam, cpu = c.distro.family, c.dev.cpu_vendor
    micro = {("debian", "intel"): "intel-microcode", ("debian", "amd"): "amd64-microcode",
             ("arch", "intel"): "intel-ucode", ("arch", "amd"): "amd-ucode",
             ("fedora", "intel"): "microcode_ctl"}.get((fam, cpu))
    firmware = {"debian": "linux-firmware", "fedora": "linux-firmware", "arch": "linux-firmware"}.get(fam)
    if fam == "debian" and c.distro.id == "debian":
        firmware = "firmware-linux"                   # Debian proper names the metapackage differently from Ubuntu
    return [p for p in (micro, firmware) if p]


def missing_base_packages(c: Ctx) -> list[str]:
    return [p for p in base_packages(c) if not dist.installed_version(c.distro, p)]


def base_detect(c: Ctx) -> str:
    return "available" if missing_base_packages(c) else "applied"


def base_note(c: Ctx) -> str:
    miss = missing_base_packages(c)
    return ("Missing: " + ", ".join(miss) + ".") if miss else ""


def base_apply(c: Ctx, log: Log) -> None:
    miss = missing_base_packages(c)
    argv = install_argv(c.distro.family, miss)
    if not miss:
        return
    if argv is None:
        raise RuntimeError("No automatic install on this distribution. Install: " + ", ".join(miss))
    sh(argv, log, 1200)


# ------------------------------------------------------------------ Surface Book: detach daemon enabled for everyone

DTX_SYSTEM = "surface-dtx-daemon.service"
DTX_USER = "surface-dtx-userd.service"


def dtx_detect(c: Ctx) -> str:
    from ..pkg import planner
    if not planner.dtx_installed():
        return "available"
    return "applied" if _enabled("is-enabled", DTX_SYSTEM) and _enabled("--global", "is-enabled", DTX_USER) \
        else "available"


def dtx_apply(c: Ctx, log: Log) -> None:
    from ..pkg import planner
    if not planner.dtx_installed():
        argv = install_argv(c.distro.family, ["surface-dtx-daemon"])
        if argv is None:
            raise RuntimeError("No automatic install on this distribution; install surface-dtx-daemon yourself")
        sh(argv, log, 900)
    sh(["systemctl", "enable", "--now", DTX_SYSTEM], log)
    sh(["systemctl", "--global", "enable", DTX_USER], log)        # every account, including ones made later
    for user in planner.active_session_users():                   # and start it now for whoever is logged in
        sysfs.run(["systemctl", "--user", f"--machine={user}@.host", "start", DTX_USER], timeout=30)


def dtx_revert(c: Ctx, log: Log) -> None:
    from ..pkg import planner
    sh(["systemctl", "--global", "disable", DTX_USER], log)
    sh(["systemctl", "disable", "--now", DTX_SYSTEM], log)
    for user in planner.active_session_users():
        sysfs.run(["systemctl", "--user", f"--machine={user}@.host", "stop", DTX_USER], timeout=30)
