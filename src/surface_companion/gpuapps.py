"""Which graphics chip each app starts on.

Linux cannot move a running program between GPUs, so the choice is made at launch: games and game launchers start on
the NVIDIA GPU, everything else stays on the built-in one, and any app can be switched by hand. It works by putting a
copy of the app's menu entry in ~/.local/share/applications, starting through surface-companion-gpu, which falls back
to the built-in GPU when the NVIDIA one is not there. Files the user made themselves are never touched.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import sysfs

RUNNER = "surface-companion-gpu"
MARKER = "X-SurfaceCompanion-GPU="
SYSTEM_DIRS = ("/usr/share/applications", "/var/lib/flatpak/exports/share/applications")
LOCAL_DIR = "/usr/local/share/applications"          # where the Steam fix writes its system-wide entry
LAUNCHERS = ("steam", "com.valvesoftware.Steam", "net.lutris.Lutris", "lutris", "com.heroicgameslauncher.hgl",
             "heroic", "org.prismlauncher.PrismLauncher", "com.usebottles.bottles")
WANTS_GPU = re.compile(r"^(PrefersNonDefaultGPU|X-KDE-RunOnDiscreteGpu)=true$", re.M)


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def user_dir() -> Path:
    return sysfs.p(str(_home() / ".local/share/applications"))


def _config() -> Path:
    return sysfs.p(str(_home() / ".config/surface-companion/gpu-apps.json"))


def settings() -> dict:
    try:
        data = json.loads(_config().read_text())
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    apps = data.get("apps")
    return {"automatic": bool(data.get("automatic", True)), "apps": apps if isinstance(apps, dict) else {}}


def _save(data: dict) -> None:
    _config().parent.mkdir(parents=True, exist_ok=True)
    _config().write_text(json.dumps(data, indent=1))


def _main_section(text: str) -> str:
    return re.split(r"^\[(?!Desktop Entry\])", text, maxsplit=1, flags=re.M)[0]


def _value(text: str, key: str) -> str | None:
    m = re.search(rf"^{key}=(.*)$", _main_section(text), re.M)
    return m.group(1).strip() if m else None


def _sources() -> dict[str, str]:
    """App id -> the installed menu entry's text. Later system directories don't override earlier ones."""
    found: dict[str, str] = {}
    dirs = [*SYSTEM_DIRS, str(_home() / ".local/share/flatpak/exports/share/applications")]
    for d in dirs:
        for f in sysfs.glob(f"{d}/*.desktop"):
            text = sysfs.read(f)
            if text and f.stem not in found:
                found[f.stem] = text
    return found


def _ours(path: Path) -> bool:
    try:
        return MARKER in path.read_text(errors="replace")
    except OSError:
        return False


def _steams_link(path: Path) -> bool:
    """A symlink that Steam's own installer made (or that points nowhere): safe to replace with our entry."""
    try:
        return path.is_symlink() and (not path.exists() or "/.steam/" in str(path.resolve()))
    except OSError:
        return True


def apps() -> list[dict]:
    """Apps that show in the menu, games first, with the chip each one will start on."""
    chosen = settings()["apps"]
    out = []
    for app_id, text in _sources().items():
        if _value(text, "NoDisplay") == "true" or _value(text, "Type") != "Application" or not _value(text, "Exec"):
            continue
        categories = (_value(text, "Categories") or "").split(";")
        game = "Game" in categories or app_id in LAUNCHERS
        default = "nvidia" if game or WANTS_GPU.search(text) else "intel"
        mine = user_dir() / f"{app_id}.desktop"
        out.append({"id": app_id, "name": _value(text, "Name") or app_id, "game": game,
                    "gpu": chosen.get(app_id, default), "default": default,
                    "yours": (mine.exists() or mine.is_symlink()) and not _ours(mine) and not _steams_link(mine)})
    return sorted(out, key=lambda a: (not a["game"], a["name"].lower()))


def entry(text: str, gpu: str, wrap: str | None = None) -> str:
    """The menu entry rewritten to start on `gpu`, and through the `wrap` command when there is one."""
    text = re.sub(rf"^({MARKER}|DBusActivatable=|PrefersNonDefaultGPU=|X-KDE-RunOnDiscreteGpu=).*\n?", "", text,
                  flags=re.M)
    prefix = (f"{RUNNER} " if gpu == "nvidia" else "") + (f"{wrap} " if wrap else "")
    if prefix:
        text = re.sub(r"^Exec=(.+)$", lambda m: f"Exec={prefix}{m.group(1)}", text, flags=re.M)
    return text.replace("[Desktop Entry]\n", f"[Desktop Entry]\n{MARKER}{gpu}\nDBusActivatable=false\n", 1)


def sync() -> int:
    """Make the user's menu entries match the choices. Returns how many files changed."""
    from . import steamgs
    cfg = settings()
    want: dict[str, str] = {}
    gpu_on = cfg["automatic"] and sysfs.have(RUNNER)
    steam_wrap = (steamgs.WRAPPER if steamgs.enabled() and steamgs.settings()["scope"] == "steam"
                  and sysfs.have(steamgs.WRAPPER) else None)
    if gpu_on or steam_wrap:
        sources = _sources()
        for app in apps():
            app_id, text = app["id"], sources[app["id"]]
            if app["yours"]:
                continue
            system_forces = "__NV_PRIME" in (sysfs.read(f"{LOCAL_DIR}/{app_id}.desktop", "") or "")
            on_nvidia = gpu_on and (app["gpu"] == "nvidia" or system_forces or WANTS_GPU.search(text))
            wrap = steam_wrap if app_id == steamgs.STEAM_ID else None
            if on_nvidia or wrap:
                keeps_nvidia = system_forces and sysfs.have(RUNNER)       # the system-wide Steam fix, even when "automatic" is off
                want[app_id] = entry(text + "\n", app["gpu"] if gpu_on else "nvidia" if keeps_nvidia else "intel", wrap)
    changed = 0
    folder = user_dir()
    for f in sorted(folder.glob("*.desktop")) if folder.is_dir() else []:
        if f.stem not in want and _ours(f):
            f.unlink()
            changed += 1
    for app_id, text in want.items():
        f = folder / f"{app_id}.desktop"
        if f.is_symlink():                       # Steam's own link, often broken: writing through it fails
            f.unlink()
        if not f.exists() or f.read_text(errors="replace") != text:
            folder.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
            changed += 1
    return changed


def choose(app_id: str, gpu: str) -> None:
    if gpu not in ("intel", "nvidia"):
        raise ValueError(gpu)
    cfg = settings()
    cfg["apps"][app_id] = gpu
    _save(cfg)
    sync()


def set_automatic(on: bool) -> None:
    cfg = settings()
    cfg["automatic"] = bool(on)
    _save(cfg)
    sync()
