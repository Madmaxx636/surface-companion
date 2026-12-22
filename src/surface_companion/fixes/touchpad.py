"""Puts back the touchpad click settings that release 0.19.3 changed on KDE.

That release switched KDE touchpads to corner right-click and tap to click, and remembered the earlier values. The
fix was removed again, so this restores those values once, for anyone who had it applied, and forgets them.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .. import sysfs
from ..hw.touchpad import pads
from .base import Log

RC = "kcminputrc"
KEYS = ("ClickMethod", "TapToClick")


def _kde() -> bool:
    return "kde" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower() and sysfs.have("kwriteconfig6") \
        and sysfs.have("kreadconfig6")


def _groups(pad: dict) -> list[str]:
    args = []
    for g in ("Libinput", str(pad["vendor"]), str(pad["product"]), pad["name"]):
        args += ["--group", g]
    return args


def _read(pad: dict, key: str) -> str:
    return sysfs.run(["kreadconfig6", "--file", RC, *_groups(pad), "--key", key]).stdout.strip()


def _write(pad: dict, key: str, value: str) -> None:
    sysfs.run(["kwriteconfig6", "--file", RC, *_groups(pad), "--key", key, value])


def _live(pad: dict, prop: str, value: bool, log: Log) -> None:
    r = sysfs.run(["busctl", "--user", "set-property", "org.kde.KWin", f"/org/kde/KWin/InputDevice/{pad['event']}",
                   "org.kde.KWin.InputDevice", prop, "b", "true" if value else "false"])
    if r.returncode:
        log(f"Couldn't change {pad['name']} in the running session; it takes effect at your next login.")


def _memo() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "surface-companion/touchpad-before.json"


def restore(log=lambda m: None) -> bool:
    """Undo what 0.19.3 did, once. False when there is nothing to undo."""
    m = _memo()
    try:
        before = json.loads(m.read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(before, dict) or not all(isinstance(v, dict) for v in before.values()):
        return False
    if _kde():
        for pad in pads():
            old = before.get(pad["name"]) or {}
            for k in KEYS:
                if old.get(k):
                    _write(pad, k, old[k])
            if old.get("ClickMethod"):
                _live(pad, "clickMethodAreas" if old["ClickMethod"] == "1" else "clickMethodClickfinger", True, log)
            if old.get("TapToClick"):
                _live(pad, "tapToClick", old["TapToClick"] == "true", log)
    m.unlink(missing_ok=True)
    return True
