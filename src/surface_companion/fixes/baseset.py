"""Fixes every supported Surface gets, whatever the model."""
from __future__ import annotations

import shutil

from .. import records, sysfs
from ..hw import perf
from .base import Ctx, Log, sh, write_managed, remove_managed, is_managed
from . import bootloader

# ------------------------------------------------------------------ profile follows the charger

PROFILE_RULE = "/etc/udev/rules.d/90-surface-companion-power-profile.rules"
PROFILE_CTL = "/usr/bin/powerprofilesctl"


def _profile_rule() -> str:
    line = 'SUBSYSTEM=="power_supply", ATTR{{type}}=="Mains", ATTR{{online}}=="{}", RUN+="' + PROFILE_CTL + ' set {}"\n'
    return line.format(1, "performance") + line.format(0, "balanced")


def profiles_applies(c: Ctx) -> bool:
    return sysfs.p(PROFILE_CTL).exists() or shutil.which("powerprofilesctl") is not None


APP_PROFILE_KEYS = ("power_modes", "auto_profile", "profile")    # settings that mean the app picks the profile


def app_picks_profile() -> bool:
    """A power mode, an automatic pair or a fixed profile chosen in the app, which the rule would fight with."""
    return any(k in (records.load("settings.json") or {}) for k in APP_PROFILE_KEYS)


def profiles_detect(c: Ctx) -> str:
    if is_managed(PROFILE_RULE):
        return "applied"
    return "not-needed" if app_picks_profile() and perf.state()["available"] else "available"


def profiles_note(c: Ctx) -> str:
    return "The mode you chose on the Performance page decides this now." if profiles_detect(c) == "not-needed" else ""


def profiles_apply(c: Ctx, log: Log) -> None:
    write_managed(PROFILE_RULE, _profile_rule())
    log(f"wrote {PROFILE_RULE}")
    sh(["udevadm", "control", "--reload"], log)
    sh(["udevadm", "trigger", "--subsystem-match=power_supply"], log)


def profiles_revert(c: Ctx, log: Log) -> None:
    remove_managed(PROFILE_RULE)
    sh(["udevadm", "control", "--reload"], log)


def profiles_preview(c: Ctx) -> list[str]:
    return [f"write {PROFILE_RULE}: 'performance' on mains, 'balanced' on battery (powerprofilesctl)"]


# ------------------------------------------------------------------ boot the Surface kernel (GRUB)

GRUB_DEFAULT_DROPIN = "/etc/default/grub.d/60-surface-companion-default-kernel.cfg"
# GRUB reads this as shell each time its menu is rebuilt, so it always names the newest Surface kernel.
GRUB_BODY = ("GRUB_TOP_LEVEL=\"$(ls -1 /boot/vmlinuz-*surface* 2>/dev/null | grep -v '\\.old$' | sort -V "
             "| tail -n 1)\"\n")


def grub_applies(c: Ctx) -> bool:
    return (c.distro.family == "debian" and bootloader.method() == "grub-dropin"
            and bool(sysfs.glob("/boot/vmlinuz-*surface*"))
            and "GRUB_TOP_LEVEL" in (sysfs.read("/etc/grub.d/10_linux", "") or ""))


def grub_detect(c: Ctx) -> str:
    return "applied" if is_managed(GRUB_DEFAULT_DROPIN) else "available"


def grub_apply(c: Ctx, log: Log) -> None:
    write_managed(GRUB_DEFAULT_DROPIN, GRUB_BODY)
    log(f"wrote {GRUB_DEFAULT_DROPIN}")
    sh(["update-grub"], log)


def grub_revert(c: Ctx, log: Log) -> None:
    remove_managed(GRUB_DEFAULT_DROPIN)
    sh(["update-grub"], log)


def grub_preview(c: Ctx) -> list[str]:
    return [f"write {GRUB_DEFAULT_DROPIN}", "run update-grub"]


# ------------------------------------------------------------------ a blacklisted performance-mode driver

UNBLOCKED = "/var/lib/surface-companion/unblocked-platform-profile"     # the file and line that were taken out
PROFILE_DRIVER = "surface_platform_profile"


def blocked_applies(c: Ctx) -> bool:
    return sysfs.p(UNBLOCKED).exists() or (perf.blocked_by() or "").startswith("/etc/modprobe.d/")


def blocked_detect(c: Ctx) -> str:
    return "available" if perf.blocked_by() else "applied"


def blocked_apply(c: Ctx, log: Log) -> None:
    path = perf.blocked_by()
    if not path or not path.startswith("/etc/modprobe.d/"):
        raise RuntimeError("The line that blocks the driver is not in /etc/modprobe.d; remove it by hand")
    text = sysfs.read(path, "") or ""
    keep, taken = [], []
    for line in text.splitlines():
        words = line.split()
        blocks = len(words) == 2 and words[0] == "blacklist" and words[1].replace("-", "_") == PROFILE_DRIVER
        (taken if blocks else keep).append(line)
    sysfs.p(UNBLOCKED).parent.mkdir(parents=True, exist_ok=True)
    sysfs.p(UNBLOCKED).write_text(path + "\n" + "\n".join(taken) + "\n")
    sysfs.p(path).write_text("".join(line + "\n" for line in keep))
    log(f"removed the line blocking {PROFILE_DRIVER} from {path}")
    if sysfs.have("update-initramfs"):
        sh(["update-initramfs", "-u"], log, 900)
    sh(["modprobe", PROFILE_DRIVER], log)


def blocked_revert(c: Ctx, log: Log) -> None:
    saved = (sysfs.read(UNBLOCKED, "") or "").splitlines()
    if len(saved) < 2:
        raise RuntimeError("Nothing was saved to put back")
    path, lines = saved[0], saved[1:]
    old = sysfs.read(path, "") or ""
    sysfs.p(path).write_text("".join(x + "\n" for x in old.splitlines() + lines))
    sysfs.p(UNBLOCKED).unlink()
    if sysfs.have("update-initramfs"):
        sh(["update-initramfs", "-u"], log, 900)
    log(f"put the line back in {path}; restart to finish")


# ------------------------------------------------------------------ Surface Book: the modules detaching needs

BOOK_MODULES = ("surface_aggregator", "surface_dtx", "surface_hotplug")
BOOK_MODULES_CONF = "/etc/modules-load.d/surface-companion-book.conf"


def modules_loaded() -> dict[str, bool]:
    return {m: sysfs.p(f"/sys/module/{m}").exists() for m in BOOK_MODULES}


def book_applies(c: Ctx) -> bool:
    return c.dev.surface_kernel and c.dev.model_in(("Surface Book 2", "Surface Book 3"))


def book_detect(c: Ctx) -> str:
    return "applied" if all(modules_loaded().values()) else "available"


def book_note(c: Ctx) -> str:
    missing = [m for m, there in modules_loaded().items() if not there]
    return f"Not loaded now: {', '.join(missing)}." if missing else ""


def book_apply(c: Ctx, log: Log) -> None:
    write_managed(BOOK_MODULES_CONF, "".join(m + "\n" for m in BOOK_MODULES))
    for m in BOOK_MODULES:
        sh(["modprobe", m], log)


def book_revert(c: Ctx, log: Log) -> None:
    remove_managed(BOOK_MODULES_CONF)
    log("removed; the modules stay loaded until a restart")
