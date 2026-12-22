"""Start every Steam game inside gamescope, by giving each installed game a launch option.

Steam has no "wrap every game" setting, but each game can have a launch option, and `surface-companion-game
%command%` is one. This fills it in for every installed game that has no launch option of its own, and takes it out
again when the feature is switched off. Games whose launch option you have written yourself are never touched, and a
game whose option you clear on purpose is not filled in again.

Steam keeps these settings in memory and writes them when it closes, so the files are only changed while Steam is not
running; the app does it when Steam is closed (and the launcher right before it starts Steam).
"""
from __future__ import annotations

import json
import time
import os
import re
from pathlib import Path

from . import steamvdf as vdf
from . import sysfs

OPTION = "surface-companion-game %command%"
BACKUP = ".surface-companion.bak"
NOT_GAMES = re.compile(r"^(Proton\b|Steam Linux Runtime|Steamworks Common Redistributables|SteamVR|Steam Play\b)", re.I)


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def steam_roots() -> list[Path]:
    seen, out = set(), []
    for rel in (".local/share/Steam", ".steam/steam", ".steam/debian-installation"):
        p = sysfs.p(str(_home() / rel))
        try:
            real = p.resolve()
        except OSError:
            continue
        if real not in seen and (real / "steamapps").is_dir():
            seen.add(real)
            out.append(real)
    return out


def _libraries(root: Path) -> list[Path]:
    libs = [root / "steamapps"]
    try:
        tree = vdf.parse((root / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8", errors="replace"))
    except (OSError, vdf.VdfError):
        return libs
    top = vdf.child(tree, "libraryfolders") or []
    for _, v in top:
        if isinstance(v, list) and vdf.get(v, "path"):
            lib = Path(sysfs.p(vdf.get(v, "path"))) / "steamapps"
            if lib not in libs and lib.is_dir():
                libs.append(lib)
    return libs


def installed_games() -> dict[str, str]:
    """App id -> name of every installed game (tools such as Proton and the Steam runtimes are left out)."""
    found: dict[str, str] = {}
    for root in steam_roots():
        for lib in _libraries(root):
            for f in sorted(lib.glob("appmanifest_*.acf")):
                try:
                    app = vdf.child(vdf.parse(f.read_text(encoding="utf-8", errors="replace")), "AppState") or []
                except (OSError, vdf.VdfError):
                    continue
                appid, name = vdf.get(app, "appid"), vdf.get(app, "name") or ""
                if appid and appid.isdigit() and not NOT_GAMES.match(name):
                    found[appid] = name
    return found


def _configs() -> list[Path]:
    return [f for root in steam_roots() for f in sorted((root / "userdata").glob("*/config/localconfig.vdf"))]


def steam_running() -> bool:
    return sysfs.run(["pgrep", "-x", "steam"]).returncode == 0


def _state_file() -> Path:
    return sysfs.p(str(_home() / ".config/surface-companion/steam-games.json"))


def _state() -> dict:
    try:
        data = json.loads(_state_file().read_text())
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return {k: [x for x in data[k] if isinstance(x, str)] if isinstance(data.get(k), list) else []
            for k in ("managed", "declined")}


def _save_state(state: dict) -> None:
    _state_file().parent.mkdir(parents=True, exist_ok=True)
    _state_file().write_text(json.dumps(state, indent=1))


def _apps_block(tree: vdf.Node, create: bool) -> vdf.Node | None:
    node = tree
    for key in ("UserLocalConfigStore", "Software", "Valve", "Steam", "apps"):
        node = vdf.child(node, key, create)
        if node is None:
            return None
    return node


def sync(enabled: bool, dry_run: bool = False) -> str:
    """Make the launch options match. Returns a short sentence about what happened ("" when nothing was needed).
    With dry_run nothing is written and Steam may be running; the sentence says how many games would change."""
    configs = _configs()
    if not configs:
        return ""
    if steam_running() and not dry_run:
        return "Steam is running; the games are set up as soon as it is closed."
    state = _state()
    games = installed_games() if enabled else {}
    changed = 0
    for path in configs:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not vdf.roundtrips(text):
            return f"Couldn't safely read {path.name}; the games were left as they are."
        tree = vdf.parse(text)
        apps = _apps_block(tree, create=enabled)
        if apps is None:
            continue
        for appid, name in games.items():
            if appid in state["declined"]:
                continue
            block = vdf.child(apps, appid, create=True)
            current = vdf.get(block, "LaunchOptions") or ""
            if current == OPTION:
                continue
            if current == "" and appid in state["managed"]:           # it was ours and has been cleared: leave it
                state["declined"].append(appid)
                continue
            if current == "":
                vdf.put(block, "LaunchOptions", OPTION)
                if appid not in state["managed"]:
                    state["managed"].append(appid)
                changed += 1
        if not enabled:
            for _, block in apps:
                if isinstance(block, list) and vdf.get(block, "LaunchOptions") == OPTION:
                    vdf.remove(block, "LaunchOptions")
                    changed += 1
        new = vdf.dump(tree)
        if new != text and not dry_run:
            backup = path.with_name(path.name + BACKUP)
            if not backup.exists():
                backup.write_text(text, encoding="utf-8")
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(new, encoding="utf-8")
            os.chmod(tmp, path.stat().st_mode & 0o777)
            os.replace(tmp, path)
    if dry_run:
        return f"{changed} game{'s' if changed != 1 else ''} would change." if changed else ""
    if not enabled:
        state["managed"] = []
    _save_state(state)
    return f"{changed} game{'s' if changed != 1 else ''} changed." if changed else ""


def pending(enabled: bool) -> bool:
    """True when some game's launch option still has to be written (or removed), which needs Steam closed."""
    return bool(sync(enabled, dry_run=True))


def game_running() -> bool:
    """Steam starts every game through a helper called reaper; closing Steam would stop the game."""
    return sysfs.run(["pgrep", "-x", "reaper"]).returncode == 0


def restart_steam(enabled: bool, log=lambda _: None, wait: float = 45.0, sleep=time.sleep) -> str:
    """Close Steam, set the games up, and open Steam again. Refuses while a game is running."""
    if game_running():
        return "A game is running. Quit it first; closing Steam would stop it."
    if steam_running():
        log("closing Steam")
        sysfs.run(["steam", "-shutdown"], timeout=20)
        waited = 0.0
        while steam_running() and waited < wait:
            sleep(1)
            waited += 1
        if steam_running():
            return "Steam didn't close. Close it yourself, and the games are set up when it has."
    note = sync(enabled)
    log(note or "nothing to change")
    import subprocess
    subprocess.Popen(["steam"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)  # noqa: S603,S607
    return (note + " " if note else "") + "Steam is starting again."
