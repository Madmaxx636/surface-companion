"""Surface Book: take the NVIDIA GPU off the bus before the latch opens, and bring it back afterwards.

NVIDIA's driver cannot cope with its GPU being pulled while a program has it open. It waits inside the kernel for the
program to let go ("Attempting to remove device ... with non-zero usage count!"), and until then nothing can set the
returning GPU up, so it stays missing until a restart. Looking for such programs when the button is pressed is not
enough on its own, because one can open the GPU a moment later. So before the latch may open, the GPU is removed from
the PCI bus in software, while it is still there. Once that has finished, pulling the screen involves no NVIDIA code at
all; if it does not finish, the screen stays locked.

release() is what the detach handler runs, restore() what the attach and abort handlers run, and recover() what the
background services use, which must never put the GPU back in the middle of a detach.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import signal
import time

from .. import sysfs
from . import book

RUN_DIR = "/run/surface-companion"
STATE = f"{RUN_DIR}/gpu-released.json"      # there while the GPU is off the bus because of us; /run empties at restart
LOCK = f"{RUN_DIR}/gpu.lock"
SERVICES = ("nvidia-persistenced.service", "nvidia-powerd.service")     # they keep the GPU open for their own reasons
REMOVE_WAIT = 20.0        # seconds; comfortably inside the detach daemon's 60-second limit for a handler
SETTLE_AFTER = 90.0       # this long after a release, a latch that is closed means no detach is coming any more

DTX_CONF = "/etc/surface-dtx/surface-dtx-daemon.conf"
DTX_DAEMON = "surface-dtx-daemon.service"
GUARD_NAME = "surface-companion-detach.sh"      # our detach handler (fixes/dgpu.py writes both)
RETURN_NAME = "surface-companion-attach.sh"     # our attach and detach-abort handler

# never closed on anyone's behalf: ending one of these takes the desktop down with it
DESKTOP = re.compile(r"kwin|plasmashell|gnome.?shell|mutter|xwayland|xorg|^X$|sddm|gdm|systemd|dbus|"
                     r"surface.?companion", re.I)


def _quiet(line: str) -> None:
    pass


@contextlib.contextmanager
def _one_at_a_time():
    """The detach handler, the attach handler and the background services can all be at this at once."""
    lock = None
    try:
        path = sysfs.p(LOCK)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = open(path, "w")
        fcntl.flock(lock, fcntl.LOCK_EX)
    except OSError:
        pass                        # not root: nothing done here can change anything anyway
    try:
        yield
    finally:
        if lock:
            lock.close()


def released() -> dict | None:
    """What release() wrote down, while the GPU is still off the bus because of it."""
    try:
        st = json.loads(sysfs.p(STATE).read_text())
    except (OSError, ValueError):
        return None
    return st if isinstance(st, dict) else None


def _save(st: dict) -> None:
    path = sysfs.p(STATE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    tmp.replace(path)


def mark_gone() -> None:
    """The base has been seen to come off since the release, so the next time it is there it has come back."""
    st = released()
    if st and not st.get("gone"):
        with contextlib.suppress(OSError):
            _save({**st, "gone": True})


def _stop_services(log) -> list[str]:
    stopped = []
    for unit in SERVICES:
        if sysfs.run(["systemctl", "is-active", unit]).stdout.strip() == "active":
            log(f"stopping {unit}: it keeps the GPU open")
            sysfs.run(["systemctl", "stop", unit], timeout=20)
            stopped.append(unit)
    return stopped


def _start_services(units, log) -> None:
    for unit in units:
        if unit in SERVICES:
            log(f"starting {unit} again")
            sysfs.run(["systemctl", "start", "--no-block", unit], timeout=20)


def _card_functions(address: str) -> list[str]:
    """Everything NVIDIA has in that slot (a card can carry an audio device too), the graphics function last."""
    slot = address.rsplit(".", 1)[0]
    others = [d.name for d in sysfs.glob(f"/sys/bus/pci/devices/{slot}.*")
              if d.name != address and sysfs.read(d / "vendor") == "0x10de"]
    return [*others, address]


def _removal_pending(st: dict | None) -> bool:
    """A removal that release() gave up waiting for and that has not finished: the device is still there, unbound.
    Until it has, writing to the bus would hang as well."""
    if not st or not st.get("waiting"):
        return False
    dev = sysfs.p(f"/sys/bus/pci/devices/{st['waiting']}")
    return dev.exists() and not (dev / "driver").exists()


def release(log=_quiet) -> dict:
    """Take the NVIDIA GPU off the bus so the screen can come off.

    Returns {"result": "released" | "nothing" | "busy" | "stuck", "message": str}. The screen has to stay locked on
    "busy" (nothing was changed) and on "stuck" (the driver has not let go).
    """
    with _one_at_a_time():
        if book.stuck() or _removal_pending(released()):
            return {"result": "stuck", "message": book.stuck_message()}
        g, st = book.dgpu(), released()
        if st and not g:          # still off the bus from before: this detach gets its own waiting time
            _save({**st, "time": time.monotonic(), "gone": False})
            return {"result": "released", "message": "The NVIDIA GPU is already off the bus."}
        if not g or g["driver"] != "nvidia":
            return {"result": "nothing", "message": "NVIDIA's driver is not using a GPU, so there is nothing to take off."}
        stopped = _stop_services(log)
        users = book.dgpu_users()
        if users:
            _start_services(stopped, log)
            return {"result": "busy", "users": users,
                    "message": f"The NVIDIA GPU is open in {book.describe_users(users)}."}
        _save({"address": g["address"], "services": stopped, "time": time.monotonic(), "gone": False})
        log(f"taking the NVIDIA GPU ({g['address']}) off the bus")
        for function in _card_functions(g["address"]):
            outcome = book.write_blocking(f"/sys/bus/pci/devices/{function}/remove", 1, REMOVE_WAIT)
            if outcome == "waiting":
                _save({**released(), "waiting": function})
                return {"result": "stuck", "message": book.stuck_message()}
            if outcome == "failed":
                _restore(log, time.sleep)
                return {"result": "busy", "users": [], "message": "The NVIDIA GPU could not be taken off the bus."}
        return {"result": "released", "message": "The NVIDIA GPU is off the bus."}


def restore(log=_quiet, sleep=time.sleep) -> dict:
    """Bring back a GPU that release() took off the bus, or one that did not come back by itself.

    Returns what book.rescan_dgpu returns. "detached" and "stuck" leave everything as it is, to be tried again.
    """
    with _one_at_a_time():
        return _restore(log, sleep)


def _restore(log, sleep) -> dict:
    st = released()
    if _removal_pending(st):
        return {"result": "stuck", "message": book.stuck_message()}
    res = book.rescan_dgpu(log, sleep)
    if st and res["result"] not in ("detached", "stuck"):
        _start_services(st.get("services", []), log)
        sysfs.p(STATE).unlink(missing_ok=True)
    return res


def recover(log=_quiet, sleep=time.sleep) -> dict:
    """restore(), for a background service: not while a detach may still be under way."""
    with _one_at_a_time():          # looked at under the lock, so that a release that is running finishes first
        st = released()
        if st and not detach_over(st):
            return {"result": "detaching", "message": "The NVIDIA GPU is off the bus for a detach."}
        return _restore(log, sleep)


def detach_over(st: dict) -> bool:
    """Whether the detach that `st` was released for has ended, one way or the other, with the base attached."""
    s = book.state()
    old = time.monotonic() - st.get("time", 0) >= SETTLE_AFTER
    if not s.get("dtx"):
        return old
    if s.get("base_attached") is False:
        mark_gone()
        return False
    if s.get("latch") == "opened":
        return False
    return old or bool(st.get("gone"))


def stuck_info() -> dict | None:
    """Who the driver is waiting for, when it is waiting. A GPU with a driver is not stuck, so nothing is read then."""
    g = book.dgpu()
    if not g or g["driver"] or not book.stuck():
        return None
    return {"holders": book.nvidia_holders()}


def close_holders(log=_quiet, sleep=time.sleep, kill=os.kill) -> dict:
    """Ask the programs that hold the NVIDIA GPU to close: that is what a stuck driver is waiting for.

    Returns {"closed": [...], "left": [...]}, each a list like book.nvidia_holders(). The desktop's own are not asked.
    """
    asked = []
    for u in book.nvidia_holders():
        if u["pid"] <= 1 or u["pid"] == os.getpid() or DESKTOP.search(u["comm"]):
            continue
        log(f"closing {u['comm']} (pid {u['pid']})")
        try:
            kill(u["pid"], signal.SIGTERM)
            asked.append(u)
        except OSError as e:
            log(f"it could not be closed: {e}")
    if asked:
        sleep(3)
    left = book.nvidia_holders()
    still = {u["pid"] for u in left}
    return {"closed": [u for u in asked if u["pid"] not in still], "left": left}


def handled_by_daemon() -> bool:
    """The detach daemon runs our handler for every detach, the app's button included."""
    conf = sysfs.read(DTX_CONF, "") or ""
    if not re.search(rf'^\s*exec\s*=\s*"\./{re.escape(GUARD_NAME)}"', conf, re.M):
        return False
    return sysfs.run(["systemctl", "is-active", DTX_DAEMON]).stdout.strip() == "active"
