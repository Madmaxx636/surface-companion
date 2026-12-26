"""Is the computer being used as a tablet right now?

A Surface Book says so through its detach system (dtx): the screen is off the base or turned round on it. Others,
where the kernel knows, have an input device with a tablet-mode switch (the Surface Pro's cover, on recent models).
A computer with neither gives None: we can't tell, and nothing that depends on it is offered.
"""
from __future__ import annotations

import fcntl
import os
import re

from .. import sysfs
from . import book

SW_TABLET_MODE = 1


def switch_devices() -> list[str]:
    """/dev/input/eventN of every input device that has a tablet-mode switch."""
    out = []
    for block in (sysfs.read("/proc/bus/input/devices", "") or "").split("\n\n"):
        switches = re.search(r"^B: SW=([0-9a-f ]+)$", block, re.M)
        event = re.search(r"^H: Handlers=.*\b(event\d+)\b", block, re.M)
        if switches and event and int(switches.group(1).split()[-1], 16) & (1 << SW_TABLET_MODE):
            out.append(f"/dev/input/{event.group(1)}")
    return out


def _switched(device: str) -> bool | None:
    state = bytearray(8)
    request = (2 << 30) | (len(state) << 16) | (ord("E") << 8) | 0x1B          # EVIOCGSW
    try:
        fd = os.open(sysfs.p(device), os.O_RDONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(fd, request, state, True)
        finally:
            os.close(fd)
    except OSError:
        return None
    return bool(state[0] & (1 << SW_TABLET_MODE))


def tablet_mode() -> bool | None:
    mode = book.device_mode()
    if mode:
        return mode != "laptop"
    states = [s for s in map(_switched, switch_devices()) if s is not None]
    return any(states) if states else None
