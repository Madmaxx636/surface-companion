"""Surface Book: say so when the NVIDIA GPU drops off the bus, instead of leaving a hung driver unexplained.

Run by surface-companion-watch.service. It follows the kernel journal. A deliberate detach also takes the PCIe link
down, so a link message soon after surface-dtx-daemon has been talking is not treated as a fault; "fallen off the
bus" always is.
"""
from __future__ import annotations

import json
import pwd
import re
import subprocess
import time
from pathlib import Path

from . import actionlog, sysfs
from .hw import book
from .pkg import planner

TITLE, BODY = "GPU disconnected", "GPU disconnected, save your work and reboot."
SLOT_FILE = "/var/lib/surface-companion/dgpu-slot"
DTX_UNIT = "surface-dtx-daemon.service"
FALLEN = re.compile(r"GPU has fallen off the bus", re.I)
LINK = re.compile(r"pcieport (\S+?): pciehp: .*(Link Down|Card not present)")
DETACH_WINDOW = REPEAT_AFTER = 60.0


def gpu_slot() -> str | None:
    """The PCIe port the discrete GPU hangs off, remembered so it is known even after the GPU has gone."""
    g = book.dgpu()
    if g:
        parent = sysfs.p(f"/sys/bus/pci/devices/{g['address']}").resolve().parent.name
        if re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", parent):
            try:
                sysfs.p(SLOT_FILE).parent.mkdir(parents=True, exist_ok=True)
                sysfs.p(SLOT_FILE).write_text(parent + "\n")
            except OSError:
                pass
            return parent
    return sysfs.read(SLOT_FILE) or None


class Watch:
    def __init__(self, slot: str | None, notify, now=time.monotonic):
        self.slot, self.notify, self.now = slot, notify, now
        self.detach_at = self.told_at = float("-inf")

    def line(self, message: str, unit: str = "") -> bool:
        """Feed one journal message; True if it led to a warning."""
        if unit == DTX_UNIT:
            self.detach_at = self.now()
            return False
        link = LINK.search(message)
        ours = bool(link) and link.group(1) == self.slot and self.now() - self.detach_at > DETACH_WINDOW
        if not (FALLEN.search(message) or ours) or self.now() - self.told_at < REPEAT_AFTER:
            return False
        self.told_at = self.now()
        self.notify(message)
        return True


def desktop_notify(message: str) -> None:
    actionlog.record(f"GPU disconnected: {message}")
    for name in planner.active_session_users():
        try:
            uid = pwd.getpwnam(name).pw_uid
        except KeyError:
            continue
        sysfs.run(["runuser", "-u", name, "--", "env", f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus",
                   "gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications", "--object-path",
                   "/org/freedesktop/Notifications", "--method", "org.freedesktop.Notifications.Notify",
                   "Surface Companion", "0", "dialog-warning", TITLE, BODY, "[]", "{'urgency': <byte 2>}", "0"])


def run() -> int:
    slot = gpu_slot()
    if not slot:
        print("No NVIDIA GPU has been seen on this computer; nothing to watch.")
        return 0
    watch = Watch(slot, desktop_notify)
    print(f"Watching the NVIDIA GPU on PCIe port {slot}", flush=True)
    with subprocess.Popen(["journalctl", "-f", "-n", "0", "-o", "json", "_TRANSPORT=kernel", "+",
                           f"_SYSTEMD_UNIT={DTX_UNIT}"], stdout=subprocess.PIPE, text=True) as follow:
        for raw in follow.stdout:
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            message = entry.get("MESSAGE")
            if isinstance(message, str):
                watch.line(message, entry.get("_SYSTEMD_UNIT", ""))
    return 1                                     # journalctl ended: let systemd start us again
