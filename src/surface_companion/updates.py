"""Unattended updates: Surface Companion itself, system packages (linux-surface included), Flatpak apps and firmware.

Run by surface-companion-update.service (as root, its own unit so that updating the app doesn't kill the run):
a few minutes after start-up, every 12 hours, after waking and at login. It does nothing until an administrator turns
it on. It never removes packages on Debian-family systems, skips when the battery is low or the connection is metered,
and only flashes firmware on mains power. Software centres such as Discover see the result because the package lists
and PackageKit are refreshed.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from pathlib import Path
from typing import Callable

from . import __version__, automation, sysfs
from .hw import battery
from .pkg import distro as dist, usbkit

Log = Callable[[str], None]
PARTS = ("app", "system", "flatpak", "firmware")
THROTTLE = 3600                      # login and wake can come in bursts
MIN_BATTERY, LONG = 30, 3 * 3600
CACHE = Path("/var/cache/surface-companion")


def state_path() -> Path:
    return Path(os.environ.get("SC_STATE_DIR", "/var/lib/surface-companion")) / "updates.json"


def load() -> dict:
    s = {"enabled": False, "parts": {p: True for p in PARTS}, "last_run": 0, "force": False, "result": None}
    try:
        s.update(json.loads(state_path().read_text()))
    except (OSError, ValueError):
        pass
    return s


def save(s: dict) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1))
    os.chmod(tmp, 0o644)
    os.replace(tmp, p)


def configure(enabled: bool | None = None, parts: dict | None = None) -> None:
    s = load()
    if enabled is not None:
        s["enabled"] = bool(enabled)
    for k, v in (parts or {}).items():
        if k in PARTS:
            s["parts"][k] = bool(v)
    save(s)


# ------------------------------------------------------------------ conditions

def metered() -> bool:
    if not sysfs.have("nmcli"):
        return False
    out = sysfs.run(["nmcli", "-t", "-f", "GENERAL.METERED", "device", "show"], timeout=15).stdout
    return any(line.split(":", 1)[-1].strip() == "yes" for line in out.splitlines())


def why_not_now() -> str | None:
    if automation.on_ac() is False:
        pct = (battery.state() or {}).get("percent")
        if pct is not None and pct < MIN_BATTERY:
            return f"the battery is below {MIN_BATTERY}%"
    if metered():
        return "the network connection is metered"
    return None


def restart_needed(family: str) -> bool:
    if sysfs.p("/run/reboot-required").exists():
        return True
    if family != "debian":          # the running kernel's modules are gone once a new kernel replaced it
        return not sysfs.p(f"/usr/lib/modules/{os.uname().release}").exists()
    return False


# ------------------------------------------------------------------ the parts. Each returns how much it updated.

def _run(argv: list[str], log: Log, ok=(0,), timeout: float = LONG):
    log("$ " + " ".join(argv))
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "a", "LC_ALL": "C"}
    r = sysfs.run(argv, timeout=timeout, env=env)
    if r.returncode not in ok:
        tail = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or ["no output"]
        raise RuntimeError(f"{argv[0]} failed ({r.returncode}): {tail[0]}")
    return r


def update_system(family: str, log: Log, warnings: list[str] | None = None) -> int:
    if family == "debian":
        # One broken source (a PPA with nothing for this release) makes this exit 100 although the others were
        # refreshed. Carry on and say which one, instead of never updating anything.
        refreshed = _run(["apt-get", "update"], log, ok=(0, 100))
        if refreshed.returncode:
            bad = [line[2:].strip() for line in refreshed.stderr.splitlines() if line.startswith("E:")]
            for line in bad or ["a software source could not be refreshed"]:
                log(f"warning: {line}")
                if warnings is not None:
                    warnings.append(line)
        keep = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]
        plan = _run(["apt-get", "-s", "--with-new-pkgs", "upgrade"], log).stdout
        n = sum(1 for line in plan.splitlines() if line.startswith("Inst "))
        if n:                                              # "upgrade" never removes a package
            _run(["apt-get", "-y", *keep, "--with-new-pkgs", "upgrade"], log)
    elif family == "fedora":
        listed = _run(["dnf", "-q", "check-update", "--refresh"], log, ok=(0, 100))
        n = sum(1 for line in listed.stdout.splitlines() if len(line.split()) == 3) if listed.returncode == 100 else 0
        if n:
            _run(["dnf", "-y", "upgrade"], log)
    elif family == "arch":
        _run(["pacman", "-Sy"], log)
        n = len(_run(["pacman", "-Qu"], log, ok=(0, 1)).stdout.split("\n")) - 1
        if n > 0:                                          # always a full upgrade: Arch doesn't support partial ones
            _run(["pacman", "-Su", "--noconfirm"], log)
    else:
        raise RuntimeError("Automatic package updates aren't supported on this distribution.")
    if sysfs.have("pkcon"):                                # so Discover / GNOME Software show the new state
        sysfs.run(["pkcon", "refresh", "force"], timeout=600)
    return max(n, 0)


def update_flatpak(log: Log) -> int:
    if not sysfs.have("flatpak"):
        return 0
    listed = _run(["flatpak", "remote-ls", "--system", "--updates", "--columns=ref"], log).stdout.split()
    if listed:
        _run(["flatpak", "update", "--system", "-y", "--noninteractive"], log)
    return len(listed)


def update_firmware(log: Log) -> int:
    if not sysfs.have("fwupdmgr") or automation.on_ac() is False:
        return 0
    _run(["fwupdmgr", "refresh", "--force"], log, ok=(0, 2))
    if _run(["fwupdmgr", "get-updates"], log, ok=(0, 2)).returncode == 2:
        return 0
    _run(["fwupdmgr", "update", "-y", "--no-reboot-check"], log, ok=(0, 2))
    return 1


def _version(text: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", text)[:3])


def update_app(family: str, log: Log, opener=urllib.request.urlopen) -> str | None:
    """Install a newer release's .deb, after checking it against the checksum published with it."""
    if family != "debian":
        return None
    with opener(usbkit.RELEASE_API, timeout=30) as r:
        tag = json.loads(r.read().decode()).get("tag_name", "")
    if _version(tag) <= _version(__version__):
        return None
    CACHE.mkdir(parents=True, exist_ok=True)
    name = usbkit.fetch_release_deb(CACHE, log, opener)
    _run(["apt-get", "install", "-y", str(CACHE / name)], log)
    return tag.lstrip("v")


# ------------------------------------------------------------------ one run

def run(log: Log, family: str | None = None, now: Callable[[], float] = time.time) -> dict | None:
    s = load()
    if not s["enabled"]:
        log("Automatic updates are off.")
        return None
    if not s["force"] and now() - s["last_run"] < THROTTLE:
        log("Checked recently.")
        return None
    why = why_not_now()
    if why and not s["force"]:
        log(f"Not updating now: {why}.")
        return None
    family = family or dist.detect().family
    updated, errors = {"system": 0, "flatpak": 0, "firmware": 0, "app": None}, []
    warnings: list[str] = []
    steps = {"system": lambda: update_system(family, log, warnings), "flatpak": lambda: update_flatpak(log),
             "firmware": lambda: update_firmware(log), "app": lambda: update_app(family, log)}
    for part, step in steps.items():          # the app last: installing it restarts the background service
        if not s["parts"].get(part):
            continue
        try:
            updated[part] = step()
        except Exception as e:  # noqa: BLE001 - one failing part must not stop the others
            log(f"{part}: {e}")
            errors.append(f"{part}: {e}")
    s = load()                                 # settings may have changed while this ran
    result = {"t": int(now()), "updated": updated, "errors": errors, "warnings": warnings, "restart": restart_needed(family)}
    s.update(last_run=0 if errors else int(now()), force=False, result=result)
    save(s)
    return result


def describe(result: dict) -> tuple[str, str] | None:
    """Notification title and text, or None when there is nothing worth interrupting for."""
    u = result.get("updated") or {}
    done = []
    if u.get("system"):
        done.append(f"{u['system']} package{'s' if u['system'] != 1 else ''}")
    if u.get("flatpak"):
        done.append(f"{u['flatpak']} Flatpak app{'s' if u['flatpak'] != 1 else ''}")
    if u.get("firmware"):
        done.append("firmware")
    if u.get("app"):
        done.append(f"Surface Companion {u['app']}")
    if done:
        text = "Updated " + ", ".join(done) + "."
        if result.get("restart") or u.get("firmware"):
            text += " Restart soon to finish."
        if result.get("errors"):
            text += " Some updates failed."
        return "Updates installed", text
    if result.get("errors"):
        return "An update failed", result["errors"][0]
    return None
