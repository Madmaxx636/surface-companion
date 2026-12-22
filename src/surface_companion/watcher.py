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
import threading
import time

from . import actionlog, sysfs
from .hw import book
from .pkg import planner

TITLE, BODY = "GPU disconnected", "GPU disconnected, save your work and reboot."
SLOT_FILE = "/var/lib/surface-companion/dgpu-slot"
DTX_UNIT = "surface-dtx-daemon.service"
FALLEN = re.compile(r"GPU has fallen off the bus", re.I)
LINK = re.compile(r"pcieport (\S+?): pciehp: .*(Link Down|Card not present)")
BACK = re.compile(r"pcieport (\S+?): pciehp: .*(Link Up|Card present)", re.I)
RECOVER_AFTER, RECOVER_EVERY = 6.0, 30.0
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
    def __init__(self, slot: str | None, notify, now=time.monotonic, recover=None):
        self.slot, self.notify, self.now, self.recover = slot, notify, now, recover
        self.detach_at = self.told_at = self.recover_at = float("-inf")

    def _maybe_recover(self) -> None:
        """The keyboard base may be back: have the GPU looked for once the bus has settled. At most every 30 seconds."""
        if self.recover and self.now() - self.recover_at > RECOVER_EVERY:
            self.recover_at = self.now()
            self.recover()

    def line(self, message: str, unit: str = "") -> bool:
        """Feed one journal message; True if it led to a warning."""
        if unit == DTX_UNIT:
            self.detach_at = self.now()
            self._maybe_recover()
            return False
        back = BACK.search(message)
        if back and back.group(1) == self.slot:
            self._maybe_recover()
            return False
        link = LINK.search(message)
        ours = bool(link) and link.group(1) == self.slot and self.now() - self.detach_at > DETACH_WINDOW
        if not (FALLEN.search(message) or ours) or self.now() - self.told_at < REPEAT_AFTER:
            return False
        self.told_at = self.now()
        self.notify(message)
        return True


def _show(title: str, body: str, urgency: int = 2, timeout_ms: int = 0) -> None:
    """A desktop notification for whoever is logged in; urgency 2 stays until it is dismissed."""
    for name in planner.active_session_users():
        try:
            uid = pwd.getpwnam(name).pw_uid
        except KeyError:
            continue
        sysfs.run(["runuser", "-u", name, "--", "env", f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus",
                   "gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications", "--object-path",
                   "/org/freedesktop/Notifications", "--method", "org.freedesktop.Notifications.Notify",
                   "Surface Companion", "0", "dialog-warning", title, body, "[]", f"{{'urgency': <byte {urgency}>}}",
                   str(timeout_ms)])


def desktop_notify(message: str) -> None:
    actionlog.record(f"GPU disconnected: {message}")
    _show(TITLE, BODY)


def detach_refused(programs: str) -> None:
    """Say why the hardware detach button did nothing (called by the detach handler)."""
    actionlog.record(f"Detach refused: the NVIDIA GPU is open in {programs}")
    _show("The screen stays locked", f"Close {programs} first, then press the button again. They have the NVIDIA "
          "GPU open, and removing it now would leave it missing until a restart.", urgency=1, timeout_ms=20000)


def recover_in_background() -> None:
    """After the keyboard base is put back: wait for the bus to settle, then look for the GPU if it did not come back."""
    def work():
        res = book.rescan_dgpu(lambda line: print(line, flush=True), settle=RECOVER_AFTER)
        actionlog.record(f"GPU after re-attaching the keyboard: {res['result']}: {res['message'].splitlines()[0]}")
        if res["result"] == "missing":
            desktop_notify("The NVIDIA GPU did not come back after re-attaching the keyboard base. Restart to bring it back.")
        elif res["result"] in ("rescued", "loaded"):
            print(res["message"], flush=True)
    threading.Thread(target=work, daemon=True).start()


def run() -> int:
    slot = gpu_slot()
    if not slot:
        print("No NVIDIA GPU has been seen on this computer; nothing to watch.")
        return 0
    watch = Watch(slot, desktop_notify, recover=recover_in_background)
    print(f"Watching the NVIDIA GPU on PCIe port {slot}", flush=True)
    with subprocess.Popen(["journalctl", "-f", "-n", "0", "-o", "json", "_TRANSPORT=kernel", "+",
                           f"_SYSTEMD_UNIT={DTX_UNIT}"], stdout=subprocess.PIPE, text=True, errors="replace") as follow:
        for raw in follow.stdout:
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            message = entry.get("MESSAGE")
            if isinstance(message, str):
                watch.line(message, entry.get("_SYSTEMD_UNIT", ""))
    return 1                                     # journalctl ended: let systemd start us again
