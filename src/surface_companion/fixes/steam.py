"""Games on the NVIDIA GPU (PRIME render offload), and a check that the driver really works.

Steam is started with the offload variables, so every game inherits them and needs no launch options of its own.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .. import steamgames, steamgs, sysfs
from ..hw import book
from .base import Ctx, Log, sh, write_managed, remove_managed

WIKI = "https://github.com/linux-surface/surface-hotplug/wiki"
ENV = {"__NV_PRIME_RENDER_OFFLOAD": "1", "__GLX_VENDOR_LIBRARY_NAME": "nvidia", "__VK_LAYER_NV_optimus": "NVIDIA_only"}
PREFIX = "env " + " ".join(f"{k}={v}" for k, v in ENV.items()) + " "
SOURCE = "/usr/share/applications/steam.desktop"
OVERRIDE = "/usr/local/share/applications/steam.desktop"
FLATPAK_ID = "com.valvesoftware.Steam"
FLATPAK_SYSTEM = f"/var/lib/flatpak/app/{FLATPAK_ID}"
FLATPAK_OVERRIDE = f"/var/lib/flatpak/overrides/{FLATPAK_ID}"


def _nvidia_ready() -> bool:
    """The variables break OpenGL without NVIDIA's driver, so both the GPU and the loaded driver are needed."""
    return book.dgpu() is not None and sysfs.p("/sys/module/nvidia").exists()


# ------------------------------------------------------------------ for everyone: the menu entry and Flatpak

def _deb() -> bool:
    return sysfs.p(SOURCE).exists()


def _flatpak() -> bool:
    return sysfs.p(FLATPAK_SYSTEM).exists()


def system_applies(c: Ctx) -> bool:
    return _nvidia_ready() and (_deb() or _flatpak())


def _entry_done() -> bool:
    return "__NV_PRIME_RENDER_OFFLOAD=1" in (sysfs.read(OVERRIDE, "") or "")


def _flatpak_done() -> bool:
    return "__NV_PRIME_RENDER_OFFLOAD" in (sysfs.read(FLATPAK_OVERRIDE, "") or "")


def system_detect(c: Ctx) -> str:
    return "applied" if (not _deb() or _entry_done()) and (not _flatpak() or _flatpak_done()) else "available"


def offload_entry(desktop: str) -> str:
    """The same menu entry with every Exec line (keeping its real path and arguments) started on the NVIDIA GPU."""
    text, count = re.subn(r"^Exec=(?!env __NV_PRIME)(.+)$", lambda m: "Exec=" + PREFIX + m.group(1), desktop, flags=re.M)
    if not count:
        raise RuntimeError(f"{SOURCE} has no Exec line to change")
    return text


def system_apply(c: Ctx, log: Log) -> None:
    if _deb() and not _entry_done():
        write_managed(OVERRIDE, offload_entry(sysfs.p(SOURCE).read_text()))
        log(f"wrote {OVERRIDE}")
    if _flatpak() and not _flatpak_done():
        sh(["flatpak", "override", *(f"--env={k}={v}" for k, v in ENV.items()), FLATPAK_ID], log)


def system_revert(c: Ctx, log: Log) -> None:
    remove_managed(OVERRIDE)
    if _flatpak():
        sh(["flatpak", "override", *(f"--unset-env={k}" for k in ENV), FLATPAK_ID], log)


def system_preview(c: Ctx) -> list[str]:
    out = [f"write {OVERRIDE}: Exec lines start with {PREFIX.strip()}"] if _deb() else []
    return out + ([f"flatpak override --env for {FLATPAK_ID}"] if _flatpak() else [])


# ------------------------------------------------------------------ for each person: autostart and a user Flatpak

def _home() -> Path:
    return Path(os.path.expanduser("~"))


def _autostart() -> str:
    return str(_home() / ".config/autostart/steam.desktop")


def _user_flatpak() -> bool:
    return sysfs.p(str(_home() / f".local/share/flatpak/app/{FLATPAK_ID}")).exists()


def _autostart_on() -> bool:
    text = sysfs.read(_autostart())
    return text is not None and "Hidden=true" not in text


def _user_flatpak_done() -> bool:
    return "__NV_PRIME_RENDER_OFFLOAD" in (sysfs.read(str(_home() / f".local/share/flatpak/overrides/{FLATPAK_ID}"),
                                                      "") or "")


def user_applies(c: Ctx) -> bool:
    return _nvidia_ready() and (sysfs.p(_autostart()).exists() or _user_flatpak())


def user_detect(c: Ctx) -> str:
    return "available" if _autostart_on() or (_user_flatpak() and not _user_flatpak_done()) else "applied"


def user_apply(c: Ctx, log: Log) -> None:
    if _autostart_on():
        path = sysfs.p(_autostart())
        lines = [x for x in path.read_text().splitlines() if not x.startswith("Hidden=")]
        at = lines.index("[Desktop Entry]") + 1 if "[Desktop Entry]" in lines else len(lines)
        lines.insert(at, "Hidden=true")
        path.write_text("\n".join(lines) + "\n")
        log("switched off Steam's start-at-login entry")
    if _user_flatpak() and not _user_flatpak_done():
        sh(["flatpak", "override", "--user", *(f"--env={k}={v}" for k, v in ENV.items()), FLATPAK_ID], log)


def user_revert(c: Ctx, log: Log) -> None:
    path = sysfs.p(_autostart())
    if path.exists():
        path.write_text("".join(x + "\n" for x in path.read_text().splitlines() if x != "Hidden=true"))
    if _user_flatpak():
        sh(["flatpak", "override", "--user", *(f"--unset-env={k}" for k in ENV), FLATPAK_ID], log)


# ------------------------------------------------------------------ Steam inside gamescope (upscaling for every game)

def gamescope_missing_applies(c: Ctx) -> bool:
    return steamgs.steam_installed() and not steamgs.installed()


def gamescope_missing_detect(c: Ctx) -> str:
    return "available" if not steamgs.installed() else "applied"


def _apt_candidate() -> bool:
    out = sysfs.run(["apt-cache", "policy", "gamescope"]).stdout
    return bool(out.strip()) and "Candidate: (none)" not in out


def gamescope_install(c: Ctx, log: Log) -> None:
    cmd = {"debian": ["apt-get", "-o", "DPkg::Lock::Timeout=300", "install", "-y"],
           "fedora": ["dnf", "install", "-y"],
           "arch": ["pacman", "-S", "--needed", "--noconfirm"]}.get(c.distro.family)
    if not cmd:
        raise RuntimeError("Can't install gamescope automatically on this distribution. Install the package "
                           "'gamescope' yourself and try again.")
    if c.distro.family == "debian" and not _apt_candidate():
        log("gamescope isn't in the package lists yet; refreshing them")
        sh(["apt-get", "-o", "DPkg::Lock::Timeout=300", "update"], log, 300)
        if not _apt_candidate():
            raise RuntimeError("Your package sources don't offer gamescope. On Ubuntu and Kubuntu it is in the "
                               "'universe' section, which must be switched on in Software & Updates.")
    sh(cmd + ["gamescope"], log, 900)


def gamescope_applies(c: Ctx) -> bool:
    return steamgs.steam_installed()


def gamescope_detect(c: Ctx) -> str:
    return "applied" if steamgs.enabled() else "available"


def gamescope_apply(c: Ctx, log: Log) -> None:
    if not steamgs.installed():
        raise RuntimeError("gamescope isn't installed yet. Install it first (the fix above this one does that).")
    steamgs.set_enabled(True)
    log("Games will start inside gamescope. " + (steamgs.last_note or "Close Steam and open it again."))


def gamescope_revert(c: Ctx, log: Log) -> None:
    steamgs.set_enabled(False)


def gamescope_preview(c: Ctx) -> list[str]:
    cfg = steamgs.settings()
    if cfg["scope"] == "steam":
        return ["Steam's menu entry (in your own menu folder) starts Steam inside gamescope"]
    shown = steamgs.game_command(cfg, ["<game>"], steamgs.native_size())
    return [f"Every installed game without a launch option of its own gets: {steamgames.OPTION}",
            "which then runs: " + " ".join(shown),
            "Steam's settings file is only changed while Steam is closed, and a copy is kept first."]


# ------------------------------------------------------------------ does the driver actually work?

def check_driver() -> str:
    """Empty when nvidia-smi can use the GPU (or there is nothing to check), else what is wrong."""
    g = book.dgpu()
    if g is None or not sysfs.have("nvidia-smi"):
        return ""
    r = sysfs.run(["nvidia-smi", "-L"], timeout=20)
    if r.returncode == 0 and "GPU " in r.stdout:
        return ""
    said = (r.stdout + r.stderr).strip().splitlines()
    info = sysfs.run(["lspci", "-k", "-s", g["address"]]).stdout
    used = re.search(r"Kernel driver in use:\s*(\S+)", info)
    return (f"nvidia-smi says: {said[0] if said else 'nothing'}. Kernel driver in use: "
            f"{used.group(1) if used else 'none'}." + _why(" ".join(said), used is None))


def _why(smi_said: str, unbound: bool = False) -> str:
    """The most likely reason, in words, from the kernel module state and the kernel log. Empty when unsure."""
    release = os.uname().release
    log = sysfs.run(["journalctl", "-k", "-b", "--no-pager", "-n", "3000"], timeout=20).stdout or ""
    lines = [ln for ln in log.splitlines() if re.search(r"nvidia|NVRM", ln, re.I)]
    blob = "\n".join(lines)
    if re.search(r"Key was rejected|required key not available|module verification failed|"
                 r"Lockdown: .*nvidia|Operation not permitted", blob, re.I):
        return (" Likely cause: Secure Boot refused the NVIDIA kernel module because it isn't signed with a key "
                "this computer trusts. Either enrol the signing key (the driver's installer asks for a password at "
                "the next start-up) or turn Secure Boot off in the firmware.")
    if re.search(r"version mismatch", smi_said, re.I):
        return " Likely cause: the driver was updated while the old one is still loaded. Restart."
    have_module = sysfs.run(["modinfo", "-F", "filename", "nvidia"]).returncode == 0
    if not have_module:
        dk = (sysfs.run(["dkms", "status"]).stdout or "") if sysfs.have("dkms") else ""
        mine = [ln for ln in dk.splitlines() if "nvidia" in ln.lower() and release in ln]
        if mine and not re.search(r"installed", mine[0]):
            return (f" Likely cause: the NVIDIA driver's DKMS build for kernel {release} didn't finish "
                    f"({mine[0].strip()}). A very new kernel can be newer than the driver supports.")
        return (f" Likely cause: the NVIDIA kernel module isn't built for kernel {release}, so there is nothing to "
                "load. This happens when the driver package (DKMS) failed to build for the newest kernel or was "
                "installed before this kernel was. A driver update, or running the NVIDIA install step again in "
                "Software, usually fixes it.")
    if not re.search(r"^nvidia\s", sysfs.read("/proc/modules", "") or "", re.M):
        err = next((ln for ln in reversed(lines) if re.search(r"fail|error|unable|probe|RmInit", ln, re.I)), "")
        return (" Likely cause: the module exists but did not load." + (f" Kernel log: {err.split(']', 1)[-1].strip()}"
                                                                         if err else ""))
    if unbound:
        err = next((ln for ln in reversed(lines) if re.search(r"NVRM|probe|fail|error|fallen|D3cold", ln, re.I)), "")
        return (" Likely cause: the NVIDIA module is loaded but nothing is using the GPU. That is what a GPU looks "
                "like when it came back (after the screen was detached and put back, or from sleep) after the module "
                "was already loaded. On the Surface Book page, “Look for the GPU again” wakes it and binds the driver; "
                "a restart also fixes it." + (f" Kernel log: {err.split(']', 1)[-1].strip()}" if err else ""))
    return ""


def broken_applies(c: Ctx) -> bool:
    return bool(check_driver())


def broken_note(c: Ctx) -> str:
    return check_driver() + " Restart if you just installed the driver."
