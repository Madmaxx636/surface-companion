"""Surface Book 2 and 3: the discrete NVIDIA GPU. Everything here follows the Surface Hotplug wiki
(Runtime-Power-Management) and the surface-dtx-daemon documentation."""
from __future__ import annotations

import re

from .. import sysfs
from ..hw import book
from ..pkg import nvidia, planner
from . import models
from .base import Ctx, Log, is_managed, remove_managed, sh, write_managed

HOTPLUG_WIKI = "https://github.com/linux-surface/surface-hotplug/wiki/Runtime-Power-Management"
BOOKS = ("Surface Book 2", "Surface Book 3")
UNIT_DIRS = ("/usr/lib/systemd/system", "/lib/systemd/system", "/etc/systemd/system")

PM_UDEV = "/etc/udev/rules.d/80-surface-companion-nvidia-pm.rules"
PM_MODPROBE = "/etc/modprobe.d/surface-companion-dgpu.conf"
PM_UDEV_BODY = """# Enable runtime PM for NVIDIA VGA/3D controller devices on driver bind
ACTION=="bind", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x030000", TEST=="power/control", ATTR{power/control}="auto"
ACTION=="bind", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x030200", TEST=="power/control", ATTR{power/control}="auto"

# Disable runtime PM for NVIDIA VGA/3D controller devices on driver unbind
ACTION=="unbind", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x030000", TEST=="power/control", ATTR{power/control}="on"
ACTION=="unbind", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x030200", TEST=="power/control", ATTR{power/control}="on"

# Enable runtime PM for NVIDIA VGA/3D controller devices on adding device
ACTION=="add", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x030000", TEST=="power/control", ATTR{power/control}="auto"
ACTION=="add", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x030200", TEST=="power/control", ATTR{power/control}="auto"
"""
PM_MODPROBE_BODY = "# Required for auto D3cold (Surface Hotplug wiki)\noptions nvidia_drm modeset=0\noptions nvidia NVreg_DynamicPowerManagement=0x02\n"


def _unit_exists(name: str) -> bool:
    return any(sysfs.p(f"{d}/{name}").exists() for d in UNIT_DIRS)


def _is_enabled(unit: str) -> bool:
    return sysfs.run(["systemctl", "is-enabled", unit]).stdout.strip() in ("enabled", "static", "alias")


def _is_active(unit: str) -> bool:
    return sysfs.run(["systemctl", "is-active", unit]).stdout.strip() == "active"


def _files_with(dirs: tuple[str, ...], pattern: str, needle) -> list[str]:
    found = []
    for d in dirs:
        for f in sysfs.glob(f"{d}/{pattern}"):
            if needle(sysfs.read(f, "") or ""):
                found.append(f"{d}/{f.name}")
    return found


# ------------------------------------------------------------------ let the GPU power down when idle

def _pm_modprobe_files() -> list[str]:
    return _files_with(("/etc/modprobe.d", "/usr/lib/modprobe.d"), "*.conf",
                       lambda t: re.search(r"^\s*options\s+nvidia\s+.*NVreg_DynamicPowerManagement=0x0[12]\b", t, re.M) is not None)


def _pm_udev_files() -> list[str]:
    return _files_with(("/etc/udev/rules.d", "/usr/lib/udev/rules.d"), "*.rules",
                       lambda t: "0x10de" in t and 'ATTR{power/control}="auto"' in t)


PM_MODELS = ("Surface Book 2", "Surface Book 3", "Surface Laptop Studio 2")


def pm_applies(c: Ctx) -> bool:
    """Turing and newer only: Pascal (the Surface Book 2's GTX 1050/1060) never gets runtime D3."""
    if not (c.dev.model_in(PM_MODELS) and models.module_present("nvidia")):
        return False
    g = book.dgpu()
    if g is None:
        return False
    if is_managed(PM_MODPROBE):                  # one set up earlier can still be undone
        return True
    return not nvidia.pre_turing(c.dev, g)


def pm_detect(c: Ctx) -> str:
    return "applied" if _pm_modprobe_files() and _pm_udev_files() else "available"


def pm_note(c: Ctx) -> str:
    g = book.dgpu()
    live = f" Right now the GPU is {g.get('runtime_status') or 'in an unknown state'}." if g else ""
    have = sorted(set(_pm_modprobe_files() + _pm_udev_files()))
    if pm_detect(c) == "applied" and have:
        return "Set up by " + ", ".join(have) + "." + live
    return "Takes effect after a restart." + live


def pm_apply(c: Ctx, log: Log) -> None:
    written = []
    try:
        for path, body in ((PM_MODPROBE, PM_MODPROBE_BODY), (PM_UDEV, PM_UDEV_BODY)):
            if sysfs.p(path).exists() and not is_managed(path):
                raise RuntimeError(f"{path} already exists and was not made by this app; not overwriting it")
            write_managed(path, body)
            written.append(path)
        sh(["udevadm", "control", "--reload"], log)
        g = book.dgpu()
        if g:
            book.set_dgpu_power(False)            # "auto" now, as the rule does at every boot
            log("runtime power management is on for the GPU now; the driver option applies after a restart")
    except Exception:
        for p in written:
            remove_managed(p)
        raise


def pm_revert(c: Ctx, log: Log) -> None:
    for p in (PM_MODPROBE, PM_UDEV):
        if sysfs.p(p).exists() and not is_managed(p):
            raise RuntimeError(f"{p} was not made by this app; remove it yourself")
    remove_managed(PM_MODPROBE)
    remove_managed(PM_UDEV)
    sh(["udevadm", "control", "--reload"], log)
    log("removed; takes effect after a restart")


# ------------------------------------------------------------------ nvidia-persistenced keeps the GPU awake

PERSISTENCED = "nvidia-persistenced.service"


def persistenced_applies(c: Ctx) -> bool:
    return c.dev.model_in(BOOKS) and _unit_exists(PERSISTENCED)


def _persistenced_on() -> bool:
    """Running, or set to start. A unit with no [Install] section reports "static" and never starts by itself, so
    that doesn't count as on (it used to, which made this fix fail its own check on such systems)."""
    if _is_active(PERSISTENCED):
        return True
    state = sysfs.run(["systemctl", "is-enabled", PERSISTENCED]).stdout.strip()
    return state in ("enabled", "enabled-runtime", "alias", "linked", "linked-runtime")


def persistenced_detect(c: Ctx) -> str:
    return "available" if _persistenced_on() else "applied"


def persistenced_apply(c: Ctx, log: Log) -> None:
    sh(["systemctl", "disable", "--now", PERSISTENCED], log)
    if _persistenced_on():
        log("Something else still starts it, so it is being masked")
        sh(["systemctl", "mask", "--now", PERSISTENCED], log)


def persistenced_revert(c: Ctx, log: Log) -> None:
    sh(["systemctl", "unmask", PERSISTENCED], log)
    sh(["systemctl", "enable", "--now", PERSISTENCED], log)


# ------------------------------------------------------------------ NVIDIA suspend/hibernate/resume hooks

SLEEP_UNITS = ("nvidia-suspend.service", "nvidia-hibernate.service", "nvidia-resume.service")


def sleep_hooks_applies(c: Ctx) -> bool:
    return c.dev.model_in(BOOKS) and all(_unit_exists(u) for u in SLEEP_UNITS)


def sleep_hooks_detect(c: Ctx) -> str:
    return "applied" if all(_is_enabled(u) for u in SLEEP_UNITS) else "available"


def sleep_hooks_apply(c: Ctx, log: Log) -> None:
    sh(["systemctl", "enable", *SLEEP_UNITS], log)


def sleep_hooks_revert(c: Ctx, log: Log) -> None:
    sh(["systemctl", "disable", *SLEEP_UNITS], log)


# ------------------------------------------------------------------ refuse to detach while the NVIDIA GPU is busy

DTX_CONF = "/etc/surface-dtx/surface-dtx-daemon.conf"
GUARD = "/etc/surface-dtx/surface-companion-detach.sh"
STOCK = "./detach.sh"
GUARDED = "./surface-companion-detach.sh"
GUARD_NOTE = '  # Surface Companion (was "./detach.sh")'
GUARD_BODY = """#!/bin/sh
# surface-dtx detach handler: refuse to unlock the screen while programs have the NVIDIA GPU open (pulling it then
# leaves it missing until a restart), otherwise do what the stock handler does (unmount USB drives).
# A non-zero exit aborts the detach (surface-dtx-daemon docs).
anyway=/run/surface-companion/detach-anyway
if [ -n "$(find "$anyway" -mmin -1 2>/dev/null)" ]; then
    rm -f "$anyway"          # "Detach anyway" was just chosen in the app
else
    users=$(/usr/bin/surface-companiond --dgpu-users 2>/dev/null)
    if [ "$?" -eq 1 ]; then
        logger -t surface-companion "Detach refused: the NVIDIA GPU is open in $users."
        /usr/bin/surface-companiond --notify-detach-refused "$users" >/dev/null 2>&1
        exit 1
    fi
fi
dir=$(dirname "$0")
[ -x "$dir/detach.sh" ] || exit 0
exec "$dir/detach.sh"
"""
_EXEC_RE = re.compile(r'^(\s*exec\s*=\s*")([^"]*)(")(.*)$')


def _detach_exec(lines: list[str]) -> tuple[int, str] | None:
    """Index and value of the exec line in the [handler.detach] table."""
    in_table = False
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("["):
            in_table = s == "[handler.detach]"
            continue
        m = _EXEC_RE.match(ln)
        if in_table and m:
            return i, m.group(2)
    return None


def guard_applies(c: Ctx) -> bool:
    return c.dev.model_in(BOOKS) and planner.dtx_installed() and sysfs.p(DTX_CONF).exists()


def guard_detect(c: Ctx) -> str:
    found = _detach_exec((sysfs.read(DTX_CONF, "") or "").splitlines())
    return "applied" if found and found[1] == GUARDED and is_managed(GUARD) else "available"


def guard_note(c: Ctx) -> str:
    found = _detach_exec((sysfs.read(DTX_CONF, "") or "").splitlines())
    if found and found[1] not in (STOCK, "detach.sh", GUARDED):
        return f"Your detach handler is {found[1]}, so this can't be turned on without replacing it."
    return ""


def guard_apply(c: Ctx, log: Log) -> None:
    lines = (sysfs.read(DTX_CONF, "") or "").splitlines()
    found = _detach_exec(lines)
    if not found:
        raise RuntimeError(f"No [handler.detach] exec line was found in {DTX_CONF}")
    i, cur = found
    if cur == GUARDED:
        log("the guard is already set in the detach daemon's configuration")
    elif cur not in (STOCK, "detach.sh"):
        raise RuntimeError(f"{DTX_CONF} runs your own detach handler ({cur}); not replacing it")
    write_managed(GUARD, GUARD_BODY, 0o755)
    try:
        if cur != GUARDED:
            m = _EXEC_RE.match(lines[i])
            lines[i] = f'{m.group(1)}{GUARDED}{m.group(3)}{GUARD_NOTE}'
            sysfs.p(DTX_CONF).write_text("\n".join(lines) + "\n")
        sh(["systemctl", "try-restart", "surface-dtx-daemon.service"], log)
    except Exception:
        _restore_stock()
        remove_managed(GUARD)
        raise
    log("detaching now waits for programs using the NVIDIA GPU to close")


def _restore_stock() -> None:
    lines = (sysfs.read(DTX_CONF, "") or "").splitlines()
    found = _detach_exec(lines)
    if found and found[1] == GUARDED:
        m = _EXEC_RE.match(lines[found[0]])
        lines[found[0]] = f'{m.group(1)}{STOCK}{m.group(3)}'
        sysfs.p(DTX_CONF).write_text("\n".join(lines) + "\n")


def guard_revert(c: Ctx, log: Log) -> None:
    if sysfs.p(GUARD).exists() and not is_managed(GUARD):
        raise RuntimeError(f"{GUARD} was not made by this app; remove it yourself")
    _restore_stock()
    remove_managed(GUARD)
    sh(["systemctl", "try-restart", "surface-dtx-daemon.service"], log)
