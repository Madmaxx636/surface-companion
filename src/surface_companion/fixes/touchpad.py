"""Touchpad clicks the way Windows does them, on KDE Plasma (per user).

Windows presses a click anywhere on the pad, makes the bottom-right corner the right button, taps to click, and
never turns a resting thumb into a right-click. KDE's "two-finger click" method counts every contact on the pad, so a
thumb or palm that touches while you press turns the click into a right-click or, when the contact is judged a
palm, into nothing. This sets the corner-area method and tap to click for each touchpad, and applies it to the
running session so no restart is needed. The earlier values are kept so undoing it puts them back.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .. import sysfs
from .base import Ctx, Log

RC = "kcminputrc"
AREAS = "1"            # libinput's click-method bit values: 1 = button areas, 2 = clickfinger
WANTED = {"ClickMethod": AREAS, "TapToClick": "true"}
DEFAULTS = {"ClickMethod": "2", "TapToClick": "false"}


def _kde() -> bool:
    return "kde" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower() and sysfs.have("kwriteconfig6") \
        and sysfs.have("kreadconfig6")


def pads() -> list[dict]:
    """Touchpads from /proc/bus/input/devices: name, vendor, product (decimal, as KDE writes them), event node."""
    out = []
    for block in (sysfs.read("/proc/bus/input/devices", "") or "").split("\n\n"):
        name = re.search(r'^N: Name="(.*)"', block, re.M)
        ident = re.search(r"^I: .*Vendor=(\w+) Product=(\w+)", block, re.M)
        ev = re.search(r"\b(event\d+)\b", block)
        if name and ident and ev and re.search(r"touchpad", name.group(1), re.I):
            out.append({"name": name.group(1), "vendor": int(ident.group(1), 16),
                        "product": int(ident.group(2), 16), "event": ev.group(1)})
    return out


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


def applies(c: Ctx) -> bool:
    return _kde() and bool(pads())


def detect(c: Ctx) -> str:
    for pad in pads():
        if any(_read(pad, k) != v for k, v in WANTED.items()):
            return "available"
    return "applied"


def _set(pad: dict, vals: dict, log: Log) -> None:
    for k, v in vals.items():
        _write(pad, k, v)
    _live(pad, "clickMethodAreas" if vals["ClickMethod"] == AREAS else "clickMethodClickfinger", True, log)
    _live(pad, "tapToClick", vals["TapToClick"] == "true", log)


def apply(c: Ctx, log: Log) -> None:
    before = {}
    for pad in pads():
        before[pad["name"]] = {k: _read(pad, k) for k in WANTED}
        _set(pad, WANTED, log)
    m = _memo()
    if not m.exists():                                     # keep the very first values, not a second apply's
        m.parent.mkdir(parents=True, exist_ok=True)
        m.write_text(json.dumps(before))
    log("Clicks use the bottom-right corner for right-click, and tapping clicks.")


def revert(c: Ctx, log: Log) -> None:
    try:
        before = json.loads(_memo().read_text())
    except (OSError, ValueError):
        before = {}
    for pad in pads():
        old = before.get(pad["name"]) or {}
        _set(pad, {k: old.get(k) or DEFAULTS[k] for k in WANTED}, log)
    _memo().unlink(missing_ok=True)
