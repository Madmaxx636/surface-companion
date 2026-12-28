"""Surface Book: say so when the NVIDIA GPU drops off the bus, instead of leaving a hung driver unexplained.

Run by surface-companion-watch.service. It follows the kernel journal. A deliberate detach also takes the PCIe link
down, so a link message soon after surface-dtx-daemon has been talking is not treated as a fault, nor is one for a GPU
that was taken off the bus for a detach; "fallen off the bus" always is.

The detach handlers' own steps (surface-companiond --dgpu-release and --dgpu-restore) are here too, with what they
tell the person.
"""
from __future__ import annotations

import contextlib
import json
import pwd
import re
import subprocess
import threading
import time

from . import actionlog, errorlog, sysfs
from .hw import book, unplug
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
    def __init__(self, slot: str | None, notify, now=time.monotonic, recover=None, expected=lambda: False,
                 removed=lambda: None):
        self.slot, self.notify, self.now, self.recover = slot, notify, now, recover
        self.expected, self.removed = expected, removed      # the GPU is off the bus for a detach; the base came off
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
        if link and link.group(1) == self.slot and self.expected():
            self.removed()
            ours = False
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


def screen_locked(why: str) -> None:
    """Say why the screen did not unlock, when it is not a program that just needs closing."""
    actionlog.record(f"Detach refused: {why}")
    _show("The screen stays locked", why, urgency=1, timeout_ms=20000)


def _already_told(what: str) -> bool:
    """The attach handler and the watch service both look for the GPU after a re-attach: one notification is enough."""
    path = sysfs.p(f"{unplug.RUN_DIR}/gpu-told")
    try:
        last, at = path.read_text().split()
        if last == what and time.monotonic() - float(at) < REPEAT_AFTER:
            return True
    except (OSError, ValueError):
        pass
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{what} {time.monotonic()}")
    return False


def _tell_how_it_went(res: dict) -> None:
    if res["result"] in ("missing", "stuck") and _already_told(res["result"]):
        return
    if res["result"] == "missing":
        desktop_notify("The NVIDIA GPU did not come back after re-attaching the keyboard base. Restart to bring it back.")
    elif res["result"] == "stuck":
        actionlog.record(f"GPU: {res['message']}")
        _show("The NVIDIA GPU cannot be set up yet", res["message"])
    elif res["result"] in ("rescued", "loaded"):
        print(res["message"], flush=True)


def recover_in_background() -> None:
    """After the keyboard base is put back: wait for the bus to settle, then look for the GPU if it did not come back."""
    def work():
        time.sleep(RECOVER_AFTER)
        res = unplug.recover(lambda line: print(line, flush=True))
        if res["result"] == "detaching":
            return
        actionlog.record(f"GPU after re-attaching the keyboard: {res['result']}: {res['message'].splitlines()[0]}")
        _tell_how_it_went(res)
    threading.Thread(target=work, daemon=True).start()


def _say(line: str) -> None:
    print(line, flush=True)              # the detach daemon keeps what its handlers print in the journal


def release_gpu() -> int:
    """The detach handler's first step. Returns 1 to keep the screen locked."""
    try:
        res = unplug.release(_say)
    except Exception as e:  # noqa: BLE001 - a fault in here must not leave the screen impossible to detach
        errorlog.record("detach: taking the GPU off the bus", exc=e, level="warning")
        with contextlib.suppress(Exception):
            unplug.restore(_say)
        return 2
    _say(f"{res['result']}: {res['message']}")
    if res["result"] == "busy" and res.get("users"):
        detach_refused(book.describe_users(res["users"]))
        return 1
    if res["result"] in ("busy", "stuck"):
        screen_locked(res["message"])
        return 1
    if res["result"] == "released":
        actionlog.record("NVIDIA GPU taken off the bus for a detach")
    return 0


def restore_gpu() -> int:
    """The attach and detach-abort handlers' first step."""
    was_off = unplug.released() is not None
    try:
        res = unplug.restore(_say)
    except Exception as e:  # noqa: BLE001
        errorlog.record("detach: bringing the GPU back", exc=e, level="warning")
        return 1
    _say(f"{res['result']}: {res['message'].splitlines()[0]}")
    if was_off or res["result"] not in ("present", "detached"):
        actionlog.record(f"GPU after a detach: {res['result']}")
    _tell_how_it_went(res)
    return 0


def run() -> int:
    slot = gpu_slot()
    if not slot:
        print("No NVIDIA GPU has been seen on this computer; nothing to watch.")
        return 0
    watch = Watch(slot, desktop_notify, recover=recover_in_background,
                  expected=lambda: unplug.released() is not None, removed=unplug.mark_gone)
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
