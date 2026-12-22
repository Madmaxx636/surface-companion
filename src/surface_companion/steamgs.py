"""Steam inside gamescope, so every game gets upscaling (FSR or NIS) without per-game launch options.

Games are started by Steam, so they run inside whatever Steam runs in. When this is on, Steam's menu entry starts
through `surface-companion-steam`, which starts gamescope as a window the size of the screen's own mode and Steam
inside it. gamescope draws everything at a lower size (the "game resolution") and scales it up to the screen with
FSR. The screen itself always stays on its native mode, so the panel never has to scale anything.

The wrapper steps aside (starts Steam as it would have started) when gamescope is missing, when Steam is already
running (a link such as steam://rungameid/... only needs to reach it), when it is already inside gamescope, and
for a silent start in the tray.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from . import sysfs

WRAPPER = "surface-companion-steam"
STEAM_ID = "steam"              # the menu entry of the .deb / distribution package (Flatpak Steam is not supported)

# Names and factors follow AMD's FSR 1 quality modes.
SCALES = {"native": 1.0, "ultra": 0.77, "quality": 0.67, "balanced": 0.59, "performance": 0.5,
          "low": 0.42, "ultra-performance": 0.33, "minimum": 0.25}
SCALE_LABELS = {"native": "Native (no upscaling)", "ultra": "Ultra quality (77%)", "quality": "Quality (67%)",
                "balanced": "Balanced (59%)", "performance": "Performance (50%)",
                "low": "Low (42%)", "ultra-performance": "Ultra performance (33%)", "minimum": "Minimum (25%)"}
FILTERS = {"fsr": "AMD FSR", "nis": "NVIDIA image scaling (NIS)", "linear": "Smooth (linear)",
           "nearest": "Sharp pixels (nearest)"}
MODES = {"bigpicture": "Big Picture (recommended)", "desktop": "Normal Steam window"}
FPS_CAPS = (0, 30, 40, 60)
SCOPES = {"games": "Each game (recommended)", "steam": "The whole Steam window"}
DEFAULTS = {"enabled": False, "scope": "games", "auto": True, "scale": "quality", "filter": "fsr", "sharpness": 15, "fps_limit": 0,
            "overlay": False, "mode": "bigpicture"}


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def _config() -> Path:
    return sysfs.p(str(_home() / ".config/surface-companion/steam-gamescope.json"))


def settings() -> dict:
    try:
        data = json.loads(_config().read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    out = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        if key in data and isinstance(data[key], type(default)):
            out[key] = data[key]
    if out["scale"] not in SCALES:
        out["scale"] = DEFAULTS["scale"]
    if out["filter"] not in FILTERS:
        out["filter"] = DEFAULTS["filter"]
    if out["scope"] not in SCOPES:
        out["scope"] = DEFAULTS["scope"]
    if out["mode"] not in MODES:
        out["mode"] = DEFAULTS["mode"]
    out["sharpness"] = max(0, min(20, out["sharpness"]))
    if out["fps_limit"] not in FPS_CAPS:
        out["fps_limit"] = 0
    return out


def configure(**changes) -> dict:
    """Save the given settings (unknown names are an error) and bring the menu entry in line with them."""
    unknown = set(changes) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown setting: {', '.join(sorted(unknown))}")
    cfg = {**settings(), **changes}
    _config().parent.mkdir(parents=True, exist_ok=True)
    _config().write_text(json.dumps(cfg, indent=1))
    global last_note
    from . import gpuapps
    gpuapps.sync()
    last_note = refresh()
    return settings()


last_note = ""


def refresh() -> str:
    """Bring Steam's per-game launch options in line with the settings (only while Steam is closed)."""
    from . import steamgames
    cfg = settings()
    try:
        return steamgames.sync(cfg["enabled"] and cfg["scope"] == "games")
    except OSError as e:
        return f"Couldn't update Steam's game settings: {e}"


def enabled() -> bool:
    return settings()["enabled"]


def set_enabled(on: bool) -> None:
    configure(enabled=bool(on))


SEARCH = ("/usr/games", "/usr/local/bin", "/usr/local/games", "/usr/bin", "~/.local/bin", "~/bin")


def gamescope_path() -> str | None:
    """Where gamescope is: on the PATH, or in a place that a desktop session's PATH often leaves out."""
    import shutil
    found = shutil.which("gamescope")
    if found:
        return found
    for d in SEARCH:
        path = os.path.join(os.path.expanduser(d), "gamescope")
        if sysfs.p(path).is_file() and os.access(sysfs.p(path), os.X_OK):
            return path
    return None


def installed() -> bool:
    return gamescope_path() is not None


def steam_installed() -> bool:
    return sysfs.p(f"/usr/share/applications/{STEAM_ID}.desktop").exists()


# ------------------------------------------------------------------ the screen

def native_size() -> tuple[int, int] | None:
    """The built-in screen's own (preferred) mode, else that of any connected screen."""
    found: list[tuple[int, tuple[int, int]]] = []
    for d in sysfs.glob("/sys/class/drm/card*-*"):
        if (sysfs.read(d / "status") or "").strip() != "connected":
            continue
        first = ((sysfs.read(d / "modes") or "").split() or [""])[0]
        m = re.fullmatch(r"(\d+)x(\d+)", first)
        if m:
            found.append((0 if re.search(r"-(eDP|LVDS|DSI)-", d.name) else 1, (int(m[1]), int(m[2]))))
    return min(found)[1] if found else None


def _cpu_model() -> str:
    for line in (sysfs.read("/proc/cpuinfo", "") or "").splitlines():
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip()
    return ""


def hardware_budget() -> tuple[float, str]:
    """How many million pixels this machine can draw comfortably in a game, and a plain name for why.

    Steam games run on the NVIDIA GPU when there is one that works; otherwise on the built-in graphics. The numbers
    are deliberately cautious (a 1050-class chip is about 1.6 million pixels, a little over 1440x1080)."""
    from .hw import book
    g = book.dgpu()
    if g and g.get("driver") == "nvidia":
        dev = g.get("device_id") or 0
        if dev >= 0x2000:
            return 3.7, "newer NVIDIA graphics"
        if dev >= 0x1e00:
            return 2.3, "NVIDIA Turing-class graphics"
        return 1.6, "NVIDIA Pascal-class graphics"
    model = _cpu_model()
    m = re.search(r"\b(?:i[3579]-)?(\d{1,2})\d{3}(G\d|U|H|P|HQ|K)?\b", model)
    if "Intel" in model and m and re.search(r"G\d", model):
        return 1.0, "Intel Iris Plus / Xe graphics"
    if "Intel" in model:
        return 0.6, "Intel UHD graphics"
    return 0.9, "this graphics chip"


def auto_scale(native: tuple[int, int]) -> tuple[float, str]:
    """The share of the screen to draw at: as many pixels as the hardware can handle, never above native or
    below half the width (FSR gets soft past 2x)."""
    budget, why = hardware_budget()
    f = (budget * 1e6 / (native[0] * native[1])) ** 0.5
    return max(0.5, min(1.0, round(f, 2))), why


def effective(cfg: dict, native: tuple[int, int] | None) -> dict:
    """The settings to run with: the saved ones, or in auto mode the hardware's pick for size, scaler and sharpness."""
    if not cfg.get("auto") or not native:
        return cfg
    scale, _ = auto_scale(native)
    return {**cfg, "scale": scale, "filter": "fsr" if scale < 1.0 else "linear", "sharpness": 15}


def describe_auto(native: tuple[int, int]) -> str:
    scale, why = auto_scale(native)
    w, h = render_size(native, scale)
    if scale >= 1.0:
        return f"Auto: {why} can draw the full screen ({native[0]}×{native[1]}), so no upscaling is needed."
    return (f"Auto: for {why}, games draw at {w}×{h} ({round(scale * 100)}%) and are scaled up to "
            f"{native[0]}×{native[1]} with FSR.")


def render_size(native: tuple[int, int], scale) -> tuple[int, int]:
    """The game resolution for a scale (a name or a number): the screen's shape, rounded to even numbers."""
    f = scale if isinstance(scale, (int, float)) else SCALES.get(scale, 1.0)
    return tuple(max(2, int(round(v * f / 2)) * 2) for v in native)       # type: ignore[return-value]


# ------------------------------------------------------------------ the command

def command(cfg: dict, steam: list[str], native: tuple[int, int] | None, gamescope: str = "gamescope",
            mango: bool = False, desktop: str = "") -> list[str]:
    """The full command line: gamescope with the chosen scaling, then Steam."""
    cfg = effective(cfg, native)
    cmd = [gamescope]
    if native:
        w, h = render_size(native, cfg["scale"])
        cmd += ["-W", str(native[0]), "-H", str(native[1]), "-w", str(w), "-h", str(h)]
    # -e turns on gamescope's Steam integration, and with it Steam opens in Big Picture; the normal window leaves it out
    cmd += ["-f", *(["-e"] if cfg["mode"] == "bigpicture" else []), "-F", cfg["filter"]]
    if cfg["filter"] in ("fsr", "nis"):
        cmd += ["--sharpness", str(20 - cfg["sharpness"])]            # gamescope counts 0 as the sharpest
    if cfg["fps_limit"]:
        cmd += ["--framerate-limit", str(cfg["fps_limit"])]
    if cfg["overlay"] and mango:
        cmd += ["--mangoapp"]
    inner = list(steam) or ["steam"]
    if cfg["mode"] == "bigpicture" and "-gamepadui" not in inner:
        inner.insert(1, "-gamepadui")
    if cfg["mode"] == "desktop":
        # gamescope tells its programs they are in a game-console session (XDG_CURRENT_DESKTOP=gamescope and
        # GAMESCOPE_WAYLAND_DISPLAY), and Steam answers by opening Big Picture. Give it back the real desktop's name.
        inner = ["env", "-u", "GAMESCOPE_WAYLAND_DISPLAY", *([f"XDG_CURRENT_DESKTOP={desktop}"] if desktop else []),
                 *inner]
    return cmd + ["--"] + inner


# What surface-companion-gpu sets to put a program on the NVIDIA chip. gamescope itself must stay on the chip that
# drives the screen; only the game inside it goes to NVIDIA.
PRIME_VARS = ("__NV_PRIME_RENDER_OFFLOAD", "__GLX_VENDOR_LIBRARY_NAME", "__VK_LAYER_NV_optimus", "DRI_PRIME")
# Anything that can change which graphics chip or driver a program sees, or which libraries it loads. A crash report
# from the Book 2 showed gamescope picking the NVIDIA chip even with three of the offload settings removed and
# --prefer-vk-device given, so every setting of this kind moves from gamescope to the game.
GPU_ENV_PREFIXES = ("VK_", "__NV", "__GLX", "__VK", "DRI_", "MESA_", "LD_", "__EGL", "LIBGL_", "EGL_", "NVIDIA", "WLR_")


def gpu_env(env) -> dict:
    return {k: v for k, v in env.items() if k.startswith(GPU_ENV_PREFIXES) or k in PRIME_VARS}


def display_gpu() -> str | None:
    """"vendor:device" of the graphics chip that drives the built-in screen, for gamescope's --prefer-vk-device."""
    for d in sysfs.glob("/sys/class/drm/card[0-9]*-*"):
        if not re.search(r"-(eDP|LVDS|DSI)-", d.name) or (sysfs.read(d / "status") or "").strip() != "connected":
            continue
        card = d.parent / d.name.split("-", 1)[0]
        vendor, device = sysfs.read(card / "device/vendor"), sysfs.read(card / "device/device")
        if vendor and device:
            return f"{vendor[2:]}:{device[2:]}"
    return None


def game_command(cfg: dict, game: list[str], native: tuple[int, int] | None, gamescope: str = "gamescope",
                 mango: bool = False, prime: dict | None = None, device: str | None = None) -> list[str]:
    """gamescope around one game's own command line (what Steam's %command% stands for).

    With `prime` (the NVIDIA offload variables), gamescope is started without them and the game gets them."""
    cfg = effective(cfg, native)
    cmd = [gamescope]
    if native:
        w, h = render_size(native, cfg["scale"])
        cmd += ["-W", str(native[0]), "-H", str(native[1]), "-w", str(w), "-h", str(h)]
    cmd += ["-f", "-F", cfg["filter"]]
    if cfg["filter"] in ("fsr", "nis"):
        cmd += ["--sharpness", str(20 - cfg["sharpness"])]
    if cfg["fps_limit"]:
        cmd += ["--framerate-limit", str(cfg["fps_limit"])]
    if cfg["overlay"] and mango:
        cmd += ["--mangoapp"]
    if device:                                     # stay on the chip that drives the screen, whatever the environment says
        cmd += ["--prefer-vk-device", device]
    if prime:
        outer = ["env"] + [x for k in prime for x in ("-u", k)]
        return outer + cmd + ["--", "env", *(f"{k}={v}" for k, v in prime.items())] + list(game)
    return cmd + ["--"] + list(game)


def plan_game(game: list[str], env: dict | None = None) -> list[str]:
    """What to run for a game Steam is starting: the game inside gamescope, or the game untouched."""
    env = os.environ if env is None else env
    cfg = settings()
    gs = gamescope_path()
    if (not game or not cfg["enabled"] or cfg["scope"] != "games" or gs is None
            or env.get("GAMESCOPE_WAYLAND_DISPLAY")):
        return list(game)
    prime = gpu_env(env)
    return game_command(cfg, game, native_size(), gs, mango=sysfs.have("mangoapp"), prime=prime or None,
                        device=display_gpu())


STARTUP_SECONDS = 15           # gamescope dying from a signal this soon after it starts means it never got going


def failure_file() -> Path:
    return sysfs.p(str(_home() / ".local/state/surface-companion/gamescope-failure.txt"))


def last_failure() -> str:
    """One line about the last time gamescope crashed starting a game, or ''."""
    try:
        text = failure_file().read_text(errors="replace").strip().splitlines()
    except OSError:
        return ""
    return text[0] if text else ""


def _record_failure(command: list[str], signal_name: str, errors: str, env: dict | None = None) -> None:
    import time
    tail = [x for x in errors.strip().splitlines() if x.strip()][-6:]
    why = next((x for x in reversed(tail) if "terminate called" in x or "what()" in x or "rror" in x),
               tail[-1] if tail else "no message")
    try:
        failure_file().parent.mkdir(parents=True, exist_ok=True)
        failure_file().write_text(f"{time.strftime('%Y-%m-%d %H:%M')}: gamescope stopped with {signal_name} while "
                                  f"starting a game, so the game was started without it ({why[:160]}).\n"
                                  f"Command: {' '.join(command)}\n" + "\n".join(tail) + "\n"
                                  "Graphics settings that were moved from gamescope to the game:\n"
                                  + "".join(f"  {k}={v[:120]}\n" for k, v in sorted(gpu_env(env or {}).items())))
    except OSError:
        pass


def _run_watched(argv: list[str]) -> tuple[int, str, float]:
    """Run argv to the end, passing the terminal through; returns (status, last stderr text, seconds)."""
    import signal
    import subprocess
    import threading
    import time
    started = time.monotonic()
    child = subprocess.Popen(argv, stderr=subprocess.PIPE, text=True, errors="replace")
    kept: list[str] = []

    def pump():
        for line in child.stderr:                          # type: ignore[union-attr]
            sys.stderr.write(line)
            kept.append(line)
            del kept[:-40]
    t = threading.Thread(target=pump, daemon=True)
    t.start()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda n, _f: child.send_signal(n))
    status = child.wait()
    t.join(2)
    return status, "".join(kept), time.monotonic() - started


def _usage(args: list[str], name: str, what: str) -> bool:
    """"--help" is a question to us, not a program to run."""
    if args[:1] not in (["--help"], ["-h"]):
        return False
    print(f"Usage: {name} COMMAND [ARGUMENT]...\n{what}")
    return True


def game_main(argv: list[str] | None = None) -> int:
    """Start the game inside gamescope. If gamescope itself crashes straight away, start the game without it
    (and remember why) rather than leaving the player with a game that never opens."""
    import signal
    args = sys.argv[1:] if argv is None else argv
    if _usage(args, "surface-companion-game", "Runs one Steam game inside gamescope when upscaling is on; as a launch "
              "option: surface-companion-game %command%"):
        return 0
    final = plan_game(args)
    if not final:
        return 2
    if final == list(args):
        try:
            os.execvp(final[0], final)
        except OSError as e:
            print(f"surface-companion-game: could not start {final[0]}: {e}", file=sys.stderr)
            return 127
        return 0                                           # only reached if exec was replaced (tests)
    try:
        status, errors, seconds = _run_watched(final)
    except OSError as e:
        print(f"surface-companion-game: could not start gamescope ({e}); starting the game without it",
              file=sys.stderr)
        os.execvp(args[0], args)
        return 127
    if status < 0 and seconds < STARTUP_SECONDS:
        _record_failure(final, signal.Signals(-status).name, errors, dict(os.environ))
        print("surface-companion-game: gamescope crashed on start; starting the game without it", file=sys.stderr)
        os.execvp(args[0], args)
        return 127                                         # only reached if the replacement failed
    failure_file().unlink(missing_ok=True)                 # it got going this time; the old note is out of date
    return status if status >= 0 else 128 - status


def steam_running() -> bool:
    return sysfs.run(["pgrep", "-x", "steam"]).returncode == 0


def plan(steam: list[str], env: dict | None = None) -> list[str]:
    """What to run for the menu entry's own command `steam`: gamescope around it, or just `steam` untouched."""
    env = os.environ if env is None else env
    steam = list(steam) or ["steam"]
    cfg = settings()
    gs = gamescope_path()
    if (not cfg["enabled"] or cfg["scope"] != "steam" or gs is None or "-silent" in steam or env.get("GAMESCOPE_WAYLAND_DISPLAY")
            or steam_running()):
        return steam
    return command(cfg, steam, native_size(), gs, mango=sysfs.have("mangoapp"),
                   desktop=env.get("XDG_CURRENT_DESKTOP", ""))


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if _usage(args, "surface-companion-steam", "Starts Steam inside gamescope when upscaling is on for the whole window."):
        return 0
    final = plan(args)
    try:
        os.execvp(final[0], final)
    except OSError as e:
        print(f"surface-companion-steam: could not start {final[0]}: {e}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(game_main(sys.argv[2:]) if sys.argv[1:2] == ["--game"] else main())
