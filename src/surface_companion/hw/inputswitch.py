"""Keyboards and touchpads that KDE has been told to ignore.

KDE keeps an on/off switch for every input device (kcminputrc, Enabled=false). A built-in keyboard switched off there
still works in the boot menu and on a live USB, so it looks like a broken part or a bad kernel. Only the signed-in
person's session can see the switch, so this runs in the window, never in the background service.
"""
from __future__ import annotations

import os
import re

from .. import sysfs

SERVICE, BASE, IFACE = "org.kde.KWin", "/org/kde/KWin/InputDevice", "org.kde.KWin.InputDevice"
BLUETOOTH, PS2, MICROSOFT = 0x05, 0x11, 0x045e


def _kde() -> bool:
    return "kde" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower() and sysfs.have("busctl")


def _listed() -> list[dict]:
    """Input devices the kernel lists, leaving out Bluetooth ones: their names are often somebody's name."""
    out = []
    for block in (sysfs.read("/proc/bus/input/devices", "") or "").split("\n\n"):
        ident = re.search(r"^I: Bus=(\w+) Vendor=(\w+)", block, re.M)
        name = re.search(r'^N: Name="(.*)"', block, re.M)
        event = re.search(r"\b(event\d+)\b", block)
        if ident and name and event and int(ident.group(1), 16) != BLUETOOTH:
            out.append({"name": name.group(1), "event": event.group(1),
                        "bus": int(ident.group(1), 16), "vendor": int(ident.group(2), 16)})
    return out


def _builtin(d: dict) -> bool:
    """Part of the computer, or its Type Cover."""
    return d["bus"] == PS2 or (d["vendor"] == MICROSOFT and "surface" in d["name"].lower())


def _ask(d: dict) -> dict | None:
    """What KDE says about one device, or None when it says nothing."""
    r = sysfs.run(["busctl", "--user", "get-property", SERVICE, f"{BASE}/{d['event']}", IFACE,
                   "alphaNumericKeyboard", "touchpad", "enabled"])
    values = [line.split()[-1] == "true" for line in r.stdout.splitlines() if line.strip()]
    if r.returncode or len(values) != 3:
        return None
    return {**d, "keyboard": values[0], "touchpad": values[1], "enabled": values[2]}


def switched_off() -> list[dict] | None:
    """Built-in keyboards and touchpads that KDE has switched off. None when there is no way to tell (not KDE, or an
    X11 session, where KDE keeps no such switch)."""
    if not _kde():
        return None
    ours = [d for d in _listed() if _builtin(d)]
    asked = [a for a in map(_ask, ours) if a]
    if ours and not asked:
        return None
    return [d for d in asked if not d["enabled"] and (d["keyboard"] or d["touchpad"])]


def turn_on() -> list[dict]:
    """Switch them back on; KDE saves that. Returns the ones that are still off."""
    names = {d["name"] for d in switched_off() or []}
    for d in _listed():                     # every node of that name: KDE keeps one saved switch for all of them
        if d["name"] in names:
            sysfs.run(["busctl", "--user", "set-property", SERVICE, f"{BASE}/{d['event']}", IFACE,
                       "enabled", "b", "true"])
    return switched_off() or []


def what(off: list[dict]) -> str:
    """"keyboard", "touchpad" or "keyboard and touchpad"."""
    return " and ".join(k for k in ("keyboard", "touchpad") if any(d[k] for d in off))


def annotate(result: dict, off: list[dict] | None) -> dict:
    """The health check's "Keyboard and touchpad" row, with what only this session can see."""
    if not off:
        return result
    names = ", ".join(sorted({d["name"] for d in off}))
    return {**result, "status": "fail", "detail": f"KDE has your Surface's {what(off)} switched off ({names}). "
                                                  "It isn't broken.",
            "hint": "Turn it on with the button here or on the Home page.", "goto": "overview",
            "fix": "inputs_on"}


def report() -> str:
    """Every input device and whether KDE has it switched on, for the diagnostic report."""
    if not _kde():
        return "Not a KDE session: there are no per-device switches to read."
    lines = []
    for d in filter(None, map(_ask, _listed())):
        kind = "keyboard" if d["keyboard"] else "touchpad" if d["touchpad"] else "other"
        lines.append(f"{'on ' if d['enabled'] else 'OFF'}  {kind:<8}  {d['name']}  ({d['event']})")
    return "\n".join(lines) or "KDE gave no answer (on an X11 session it keeps no per-device switches)."
