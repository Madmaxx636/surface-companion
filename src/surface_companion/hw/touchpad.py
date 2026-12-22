"""What the touchpad itself sends, to find out where a missed click gets lost.

A click passes through the pad and its driver (a BTN_LEFT event), then libinput, then the desktop, then the app. This
module reads the first of those from the pad's event device; the click test compares it with what reached the window.
Reading does not grab the device, so the pointer and clicks carry on as usual.

It can also be run on its own, as root, before anything is installed:
    pkexec python3 /path/to/surface_companion/hw/touchpad.py
"""
from __future__ import annotations

import json
import os
import re
import select
import struct
import sys
import threading
import time
from pathlib import Path

try:
    from .. import sysfs
except ImportError:                                  # run directly as a script
    sysfs = None

EVENT = struct.Struct("llHHi")                       # struct input_event: time (two longs), type, code, value
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
BTN_LEFT = 0x110
ABS_PRESSURE, MT_SLOT, MT_X, MT_Y, MT_TOOL, MT_ID, MT_PRESSURE = 0x18, 0x2f, 0x35, 0x36, 0x37, 0x39, 0x3a
MT_PALM = 2
IDLE_STOP, LONGEST, KEEP = 15.0, 600.0, 500          # seconds without a reader, seconds in all, presses remembered


def _path(p: str) -> Path:
    return sysfs.p(p) if sysfs else Path(p)


def _text(p: str) -> str:
    try:
        return _path(p).read_text(errors="replace")
    except OSError:
        return ""


def pads() -> list[dict]:
    """Touchpads from /proc/bus/input/devices: name, vendor, product (decimal, as KDE writes them), event node, and
    whether the pad reports how hard it is pressed."""
    out = []
    for block in _text("/proc/bus/input/devices").split("\n\n"):
        name = re.search(r'^N: Name="(.*)"', block, re.M)
        ident = re.search(r"^I: .*Vendor=(\w+) Product=(\w+)", block, re.M)
        ev = re.search(r"\b(event\d+)\b", block)
        if not (name and ident and ev and re.search(r"touchpad|trackpad", name.group(1), re.I)):
            continue
        axes = re.search(r"^B: ABS=([0-9a-f ]+)$", block, re.M)
        bits = 0
        for word in (axes.group(1).split() if axes else []):
            bits = bits << (8 * struct.calcsize("l")) | int(word, 16)
        out.append({"name": name.group(1), "vendor": int(ident.group(1), 16), "product": int(ident.group(2), 16),
                    "event": ev.group(1), "pressure": bool(bits & (1 << ABS_PRESSURE | 1 << MT_PRESSURE))})
    return out


def _axis(fd: int, code: int) -> tuple[int, int, int] | None:
    """Current, smallest and largest value of one axis (EVIOCGABS)."""
    try:
        import fcntl
        raw = fcntl.ioctl(fd, (2 << 30) | (24 << 16) | (ord("E") << 8) | (0x40 + code), bytes(24))
    except (OSError, ImportError):
        return None
    return struct.unpack_from("iii", raw)


def where(x: float | None, y: float | None) -> str:
    """Which part of the pad, from positions between 0 and 1."""
    if x is None or y is None:
        return ""
    row = "top" if y < 1 / 3 else "bottom" if y > 2 / 3 else "middle"
    col = "left" if x < 1 / 3 else "right" if x > 2 / 3 else "centre"
    return "centre" if (row, col) == ("middle", "centre") else f"{row} {col}"


class Decoder:
    """Turns one pad's events into a record for each physical press."""
    def __init__(self, ranges: dict[int, tuple[int, int]] | None = None, slot: int = 0):
        self.ranges = ranges or {}
        self.slot = slot
        self.slots: dict[int, dict] = {}            # the kernel only sends what changed, so each slot is kept
        self.pressed: float | None = None
        self.released: float | None = None
        self.open: dict | None = None               # the press still held down
        self.since = 0.0                            # and when it went down, by the kernel's clock

    def _place(self, finger: dict, code: int) -> float | None:
        low, high = self.ranges.get(code) or (0, 0)
        v = finger.get(code)
        return None if high <= low or v is None else min(1.0, max(0.0, (v - low) / (high - low)))

    def feed(self, t: float, etype: int, code: int, value: int) -> dict | None:
        """One event; returns the record of a press when the frame it happened in is complete."""
        if etype == EV_ABS:
            if code == MT_SLOT:
                self.slot = value
            elif code in (MT_ID, MT_TOOL, MT_X, MT_Y):
                self.slots.setdefault(self.slot, {})[code] = value
        elif etype == EV_KEY and code == BTN_LEFT:
            if value == 1:
                self.pressed = t
            elif value == 0:
                self.released = t
        elif etype == EV_SYN and code == 0:
            made = None
            if self.pressed is not None:
                down = [f for f in self.slots.values() if f.get(MT_ID, -1) != -1]
                # the finger lowest on the pad is the one most likely to be doing the pressing
                low = max(down, key=lambda f: f.get(MT_Y, 0), default={})
                made = {"t": self.pressed, "fingers": len(down), "palm": any(f.get(MT_TOOL) == MT_PALM for f in down),
                        "where": where(self._place(low, MT_X), self._place(low, MT_Y)), "held": None}
                self.open, self.since, self.pressed = made, self.pressed, None
            if self.released is not None:
                if self.open is not None:
                    self.open["held"] = round(self.released - self.since, 3)
                self.open, self.released = None, None
            return made
        return None


class Watch:
    """Reads every touchpad in the background while the click test is open."""
    def __init__(self):
        self.lock = threading.Lock()
        self.presses: list[dict] = []
        self.thread: threading.Thread | None = None
        self.stopping = threading.Event()
        self.last_read = 0.0
        self.number = 0

    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self) -> dict:
        self.stop()
        found, fds = pads(), {}
        for pad in found:
            try:
                fd = os.open(_path(f"/dev/input/{pad['event']}"), os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            axes = {c: _axis(fd, c) for c in (MT_X, MT_Y, MT_SLOT)}
            fds[fd] = Decoder({c: (a[1], a[2]) for c, a in axes.items() if a}, slot=(axes[MT_SLOT] or (0,))[0])
        if not fds:
            raise RuntimeError("No touchpad could be read." if found else "No touchpad was found.")
        with self.lock:
            self.presses, self.number = [], 0
        self.last_read = time.monotonic()
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(fds, self.stopping), daemon=True)
        self.thread.start()
        return {"pads": [{"name": p["name"], "pressure": p["pressure"]} for p in found]}

    def _run(self, fds: dict, stopping: threading.Event) -> None:
        began = time.monotonic()
        rest: dict[int, bytes] = {}
        try:
            while fds and not stopping.is_set():
                now = time.monotonic()
                if now - self.last_read > IDLE_STOP or now - began > LONGEST:
                    break                          # the window went away without saying so
                for fd in select.select(list(fds), [], [], 0.1)[0]:
                    try:
                        data = os.read(fd, EVENT.size * 256)
                    except BlockingIOError:
                        continue
                    except OSError:                # unplugged, for example the Surface Book screen was detached
                        data = b""
                    if not data:
                        os.close(fd)
                        del fds[fd]
                        continue
                    data = rest.pop(fd, b"") + data
                    whole = len(data) - len(data) % EVENT.size
                    if data[whole:]:
                        rest[fd] = data[whole:]
                    for sec, usec, etype, code, value in EVENT.iter_unpack(data[:whole]):
                        press = fds[fd].feed(sec + usec / 1e6, etype, code, value)
                        if press:
                            press["t"] = time.monotonic()      # the window's clock, so the two can be matched
                            with self.lock:
                                self.number += 1
                                press["n"] = self.number
                                self.presses = (self.presses + [press])[-KEEP:]
        finally:
            for fd in fds:
                os.close(fd)

    def read(self, since: int = 0) -> dict:
        """Presses after number `since`, and whether the pad is still being read."""
        self.last_read = time.monotonic()
        with self.lock:
            return {"presses": [dict(p) for p in self.presses if p["n"] > since], "running": self.running()}

    def stop(self) -> None:
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=2)
        self.thread = None


WATCH = Watch()


# ------------------------------------------------------------------ presses against the clicks that arrived

EARLY, LATE = 0.15, 0.8                            # how long before or after its press a click may be noticed
SETTLE = 1.5                                       # after this long, what has not been matched never will be
RESULT_KEYS = ("sent", "arrived", "lost", "right", "middle", "palm", "taps")


class Tally:
    """Pairs what the pad sent with what reached the window. Times are time.monotonic() in seconds."""
    def __init__(self):
        self.presses: list[dict] = []              # sent, still waiting for a click
        self.clicks: list[tuple[float, str]] = []  # arrived, still waiting for a press
        self.done: list[tuple[dict | None, str]] = []   # (press or None for a tap, button or "" if it was lost)

    def press(self, record: dict) -> None:
        self.presses.append(record)

    def click(self, t: float, button: str) -> None:
        self.clicks.append((t, button))

    def settle(self, now: float) -> bool:
        """Match what can be matched and give up on what is too old. True if anything was decided."""
        before = len(self.done)
        for record in list(self.presses):
            hit = next((c for c in self.clicks if -EARLY <= c[0] - record["t"] <= LATE), None)
            if hit:
                self.clicks.remove(hit)
            elif now - record["t"] < SETTLE:
                continue
            self.presses.remove(record)
            self.done.append((record, hit[1] if hit else ""))
        for click in [c for c in self.clicks if now - c[0] >= SETTLE]:
            self.clicks.remove(click)
            self.done.append((None, click[1]))     # no press went with it: a tap, or another pointing device
        return len(self.done) != before

    def counts(self) -> dict:
        sent = [(r, b) for r, b in self.done if r is not None]
        return {"sent": len(sent) + len(self.presses), "arrived": sum(1 for _, b in sent if b),
                "lost": sum(1 for _, b in sent if not b), "right": sum(1 for _, b in sent if b == "right"),
                "middle": sum(1 for _, b in sent if b == "middle"), "palm": sum(1 for r, _ in sent if r["palm"]),
                "taps": sum(1 for r, _ in self.done if r is None)}


def verdict(c: dict) -> tuple[str, str]:
    """(tone, what the counts mean)."""
    sent = c["sent"]
    if not sent:
        if c["taps"]:
            return "warn", ("Clicks are arriving with no press from the touchpad: those are taps, the screen, or a "
                            "mouse. Press the pad itself until it clicks.")
        return "muted", "Press the touchpad as you normally would."
    palm = f" The touchpad marked {c['palm']} of them as a palm." if c["palm"] else ""
    if c["lost"]:
        return "bad", (f"{c['lost']} of {sent} presses reached the computer but never became a click. That is lost in "
                       "software, so it can be fixed: finish this test and send the full diagnostic report." + palm)
    odd = c["right"] + c["middle"]
    if odd:
        return "warn", (f"{odd} of {sent} presses arrived as a right or middle click, which can look like a missed "
                        "click. If you didn't mean to, set right-click to the bottom-right corner in your desktop's "
                        "touchpad settings." + palm)
    return "good", (f"All {sent} presses the touchpad sent arrived. If you press and \u201csent\u201d does not go up, "
                    "the touchpad itself missed it, and no setting can change that." + palm)


# ------------------------------------------------------------------ for the report

def _result_path() -> Path:
    return Path(os.environ.get("SC_STATE_DIR", "/var/lib/surface-companion")) / "clicktest.json"


def save_result(counts: dict) -> dict:
    keep = {k: max(0, int(counts.get(k, 0))) for k in RESULT_KEYS}
    if keep["sent"] or keep["taps"]:
        try:
            path = _result_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"when": int(time.time()), **keep}))
        except OSError:
            pass
    return keep


def report_text() -> str:
    found = pads()
    lines = [f"{p['name']}: {'reports' if p['pressure'] else 'does not report'} pressure" for p in found]
    lines = lines or ["no touchpad found"]
    quirks = _text("/etc/libinput/local-overrides.quirks")
    lines.append("pressure setting added by this app: " + ("yes" if "Surface Companion: touchpad-pressure" in quirks
                                                           else "no"))
    try:
        r = json.loads(_result_path().read_text())
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["when"]))
        lines.append(f"last click test ({when}): " + ", ".join(f"{k} {int(r.get(k, 0))}" for k in RESULT_KEYS))
    except (OSError, ValueError, KeyError, TypeError):
        lines.append("click test: not run")
    return "\n".join(lines)


def describe(press: dict) -> str:
    n = press["fingers"]
    parts = [f"{n} finger{'' if n == 1 else 's'}" if n else "no finger seen"]
    if press["palm"]:
        parts.append("marked as a palm")
    if press["where"]:
        parts.append(press["where"])
    return ", ".join(parts)


def main(seconds: float = 60.0) -> int:
    found = pads()
    for p in found:
        print(f"{p['name']}: {'reports' if p['pressure'] else 'does not report'} pressure", flush=True)
    watch = Watch()
    try:
        watch.start()
    except RuntimeError as e:
        print(f"{e} Run this with pkexec so it may read the touchpad.")
        return 1
    print(f"Press the touchpad as you normally would and count your presses. Stops in {seconds:.0f} s, or Ctrl+C.",
          flush=True)
    seen, end = 0, time.monotonic() + seconds
    try:
        while time.monotonic() < end and watch.running():
            for press in watch.read(seen)["presses"]:
                seen = press["n"]
                print(f"press {seen}: {describe(press)}", flush=True)
            time.sleep(0.1)
    except KeyboardInterrupt:
        pass
    watch.stop()
    print(f"The touchpad sent {seen} presses.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(float(sys.argv[1]) if len(sys.argv) > 1 else 60.0))
