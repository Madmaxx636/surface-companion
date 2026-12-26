"""Memory: what is using it, and keeping room free on computers with little of it.

With compressed memory (the zram fix) Linux can hold far more than its RAM, but it only compresses when it has run
short, and takes from whatever was used longest ago, which can be the window you're about to click. The keeper gets
there first: when free memory runs low it asks the kernel (cgroup v2, memory.reclaim) to compress part of the memory
of apps that have been sitting idle. Nothing is closed, and an app gets its pages back as you return to it. Dropping
the disk cache, which "RAM cleaners" do, is left alone: the kernel gives that memory up by itself when asked.

This cannot make room that isn't there. When more is open than memory and compressed memory hold, something has to
close; earlyoom or systemd-oomd (a fix) does that before the computer freezes.
"""
from __future__ import annotations

import errno
import re
import threading
import time
from pathlib import Path

from .. import sysfs

APPS = "/sys/fs/cgroup/user.slice/user-*.slice/user@*.service/app.slice"
RECLAIMABLE = "/sys/fs/cgroup/user.slice/memory.reclaim"         # there from kernel 5.19
MIN_TTL = "/sys/kernel/mm/lru_gen/min_ttl_ms"
TTL_MS = 1000
MiB, GiB = 1024 ** 2, 1024 ** 3
SMALL = 9 * GiB          # computers under this (8 GB and less) have the keeper on unless told otherwise
CHECK_EVERY = 10         # seconds between looks
IDLE_AFTER = 120         # seconds without real CPU use before an app counts as idle
BUSY = 0.02              # the share of one CPU core that counts as use
MIN_APP = 100 * MiB      # smaller apps aren't worth it
AGAIN_AFTER = 300        # leave an app alone this long after compressing it
KEEP_ZRAM = 256 * MiB    # stop when compressed memory is this close to full, so nothing spills to the disk
APP_UNIT = re.compile(r"^(app-|snap\.).*\.(scope|service)$")
# the desktop itself, sound, input methods and on-screen keyboards are never compressed early
NEVER = re.compile(r"kwin|plasmashell|gnome.?shell|pipewire|wireplumber|pulseaudio|ibus|fcitx|maliit|onboard|"
                   r"squeekboard|osk|portal", re.I)
DESKTOP_FILES = ("/usr/share/applications", "/var/lib/flatpak/exports/share/applications",
                 "/var/lib/snapd/desktop/applications")


# ------------------------------------------------------------------ facts

def meminfo() -> dict:
    text = sysfs.read("/proc/meminfo", "") or ""

    def kb(key: str) -> int:
        m = re.search(rf"^{key}:\s+(\d+)", text, re.M)
        return int(m.group(1)) * 1024 if m else 0
    return {"total": kb("MemTotal"), "available": kb("MemAvailable"), "swap_total": kb("SwapTotal"),
            "swap_free": kb("SwapFree")}


def zram() -> dict | None:
    """Compressed memory: how much it can hold and still take, how much is in it and the RAM that costs. None without."""
    rows = [f for f in (ln.split() for ln in (sysfs.read("/proc/swaps", "") or "").splitlines()[1:])
            if len(f) >= 3 and f[0].startswith("/dev/zram")]
    if not rows:
        return None
    out = {"size": 0, "free": 0, "stored": 0, "takes": 0}
    for f in rows:
        out["size"] += int(f[2]) * 1024
        out["free"] += (int(f[2]) - int(f[3])) * 1024
        stat = (sysfs.read(f"/sys/block/{f[0].rsplit('/', 1)[1]}/mm_stat", "") or "").split()
        if len(stat) >= 3:                                 # original size, compressed size, memory used
            out["stored"] += int(stat[0])
            out["takes"] += int(stat[2])
    return out


def pressure() -> float | None:
    """Share of the last 10 seconds that something waited for memory, in percent."""
    m = re.search(r"^some avg10=([\d.]+)", sysfs.read("/proc/pressure/memory", "") or "", re.M)
    return float(m.group(1)) if m else None


def guard() -> str | None:
    """The service that closes a program before a full computer freezes, if one is running."""
    for unit in ("earlyoom", "systemd-oomd"):
        if sysfs.run(["systemctl", "is-active", unit]).stdout.strip() == "active":
            return unit
    return None


def size(n: int) -> str:
    return f"{n / GiB:.1f} GB" if n >= GiB else f"{round(n / MiB)} MB"


# ------------------------------------------------------------------ apps

def app_id(unit: str) -> str:
    """The app a systemd unit belongs to: app-kde-org.kde.dolphin-1234.scope is org.kde.dolphin."""
    base = re.sub(r"\.(scope|service)$", "", unit)
    if base.startswith("snap."):
        return base.split(".")[1]
    parts = base[len("app-"):].split("@")[0].split("-")   # a "-" inside a name is written \x2d, so this is safe
    if len(parts) > 1 and re.fullmatch(r"\d+|[0-9a-f]{16,}", parts[-1]):
        parts.pop()
    if len(parts) > 1 and parts[0] in ("gnome", "kde", "plasma", "flatpak"):
        parts.pop(0)
    return re.sub(r"\\x([0-9a-f]{2})", lambda m: chr(int(m.group(1), 16)), "-".join(parts))


def title(app: str) -> str:
    """The name the menu shows for it."""
    for folder in DESKTOP_FILES:
        m = re.search(r"^Name=(.+)$", sysfs.read(f"{folder}/{app}.desktop", "") or "", re.M)
        if m:
            return m.group(1).strip()
    tail = app.rsplit(".", 1)[-1] if app.count(".") >= 2 else app
    return tail[:1].upper() + tail[1:]


def held(unit) -> int:
    """What a unit's programs hold in memory themselves. The disk cache counted against it isn't included: Linux gives
    that back by itself, so showing it would frighten and compressing it would gain nothing."""
    stat = sysfs.read(f"{unit}/memory.stat")
    if stat is None:
        return sysfs.read_int(f"{unit}/memory.current", 0)
    n = dict(line.split(" ", 1) for line in stat.splitlines() if " " in line)
    return int(n.get("anon", 0)) + int(n.get("shmem", 0))


def apps() -> list[dict]:
    """Running apps of everyone signed in, the biggest first."""
    out: dict[str, dict] = {}
    for unit in sysfs.glob(APPS + "/*") + sysfs.glob(APPS + "/*.slice/*"):
        if not APP_UNIT.match(unit.name):
            continue
        if sysfs.read_int(unit / "memory.current") is None:       # it has just closed
            continue
        memory = held(unit)
        cpu = re.search(r"usage_usec (\d+)", sysfs.read(unit / "cpu.stat", "") or "")
        app = app_id(unit.name)
        a = out.setdefault(app, {"id": app, "memory": 0, "compressed": 0, "cpu": 0, "units": []})
        a["memory"] += memory
        a["compressed"] += sysfs.read_int(unit / "memory.swap.current", 0)
        a["cpu"] += int(cpu.group(1)) if cpu else 0
        a["units"].append(str(unit))
    return sorted(out.values(), key=lambda a: -a["memory"])


def protected(app: dict) -> bool:
    return any(NEVER.search(Path(u).name) for u in app["units"])


# ------------------------------------------------------------------ compressing

def _reclaim(unit: str, amount: int) -> None:
    for text in (f"{amount} swappiness=200", str(amount)):      # older kernels don't take the second word
        try:
            sysfs.write(f"{unit}/memory.reclaim", text)
            return
        except OSError as e:
            if e.errno != errno.EINVAL:
                return                                         # it gave what it could, or the app has closed


def compress(chosen: list[dict], need: int | None = None) -> tuple[int, list[str]]:
    """Compress up to half of what each app holds, in the order given, until `need` bytes have been moved.
    Returns the bytes moved into compressed memory and the apps they came from."""
    moved, names = 0, []
    for a in chosen:
        if need is not None and moved >= need:
            break
        room = zram()
        if room is None or room["free"] < KEEP_ZRAM:
            break
        got = 0
        for unit in a["units"]:
            before = held(unit)
            ask = before // 2 if need is None else min(before // 2, need - moved - got)
            if ask < MiB:
                continue
            _reclaim(unit, ask)
            got += max(0, before - held(unit))
        if got > MiB:
            moved += got
            names.append(a["id"])
    return moved, names


def compress_now(log=lambda line: None, sleep=time.sleep) -> str:
    """The button: every app that does nothing for a few seconds, whatever the free memory is."""
    if zram() is None:
        raise RuntimeError("Compressed memory (zram) isn't set up, so there is nowhere to put it. Set it up first.")
    before = {a["id"]: a["cpu"] for a in apps()}
    log("Seeing which apps are idle…")
    sleep(3)
    idle = [a for a in apps() if a["id"] in before and a["cpu"] - before[a["id"]] <= BUSY * 3e6
            and a["memory"] >= MIN_APP and not protected(a)]
    for a in idle:
        log(f"compressing {title(a['id'])} ({size(a['memory'])})")
    moved, names = compress(idle)
    if not names:
        return "There was nothing to compress: the big apps are busy or already compressed."
    return f"Compressed {size(moved)} held by {len(names)} idle app{'s' if len(names) != 1 else ''}."


# ------------------------------------------------------------------ the keeper (runs in the service)

class Keeper:
    """Watches free memory and compresses idle apps when it runs low. `settings` is the service's saved settings:
    "ram_manager" is True or False once somebody has chosen, and until then it is on for small computers."""

    def __init__(self, settings, clock=time.monotonic):
        self.settings, self.clock = settings, clock
        self.seen: dict[str, tuple[int, float]] = {}       # app -> (CPU time used so far, when it was last busy)
        self.squeezed: dict[str, float] = {}
        self.last: dict | None = None                      # the last time it made room, for the window to say
        self._looked: float | None = None
        self._next = 0.0
        self.working = threading.Lock()

    def on(self) -> bool:
        chosen = self.settings.data.get("ram_manager")
        if chosen is None:
            return 0 < meminfo()["total"] < SMALL and zram() is not None
        return bool(chosen)

    def watch(self, running: list[dict], now: float) -> None:
        """Note which apps have used the CPU since the last look."""
        elapsed = None if self._looked is None else now - self._looked
        seen = {}
        for a in running:
            cpu, busy_at = self.seen.get(a["id"], (None, now))
            if cpu is None or elapsed is None or a["cpu"] < cpu or a["cpu"] - cpu > BUSY * elapsed * 1e6:
                busy_at = now                              # less CPU time than before: it was closed and opened
            seen[a["id"]] = (a["cpu"], busy_at)
        self.seen, self._looked = seen, now

    def idle_for(self, app: str) -> float | None:
        return self.clock() - self.seen[app][1] if app in self.seen else None

    def _may(self, a: dict) -> bool:
        return (a["memory"] >= MIN_APP and not protected(a) and (self.idle_for(a["id"]) or 0) >= IDLE_AFTER
                and self.clock() - self.squeezed.get(a["id"], -AGAIN_AFTER) >= AGAIN_AFTER)

    def tick(self) -> None:
        """Called every second by the service; does its work every CHECK_EVERY."""
        now = self.clock()
        if now < self._next:
            return
        self._next = now + CHECK_EVERY
        on = self.on()
        self._hold_working_set(on)
        if not on:
            self.seen, self._looked = {}, None
            return
        running = apps()
        self.watch(running, now)
        mem = meminfo()
        low = max(GiB, mem["total"] // 4)
        if mem["available"] >= low or zram() is None:
            return
        chosen = [a for a in running if self._may(a)]
        if chosen and self.working.acquire(blocking=False):      # compressing takes seconds: not on the service's loop
            threading.Thread(target=self._make_room, args=(chosen, low + mem["total"] // 10 - mem["available"]),
                             daemon=True).start()

    def _make_room(self, chosen: list[dict], need: int) -> None:
        try:
            moved, names = compress(chosen, need)
            for app in names:
                self.squeezed[app] = self.clock()
            if names:
                self.last = {"when": time.time(), "moved": moved, "apps": [title(n) for n in names]}
        finally:
            self.working.release()

    def _hold_working_set(self, on: bool) -> None:
        """With the keeper on, the kernel keeps the last second's worth of pages in memory instead of swapping them
        back and forth, so a full computer gets help (the program that closes one) instead of grinding to a halt."""
        have = sysfs.read_int(MIN_TTL)
        if have is None:
            return
        before = self.settings.data.get("ram_ttl_before")
        try:
            if on and have < TTL_MS:
                if before is None:
                    self.settings.set("ram_ttl_before", have)
                sysfs.write(MIN_TTL, TTL_MS)
            elif not on and before is not None:
                sysfs.write(MIN_TTL, before)
                self.settings.clear("ram_ttl_before")
        except OSError:
            pass

    def state(self) -> dict:
        rows = []
        for a in apps()[:6]:
            idle = self.idle_for(a["id"])
            rows.append({"name": title(a["id"]), "memory": a["memory"], "compressed": a["compressed"],
                         "idle": None if idle is None else int(idle)})
        return {**meminfo(), "zram": zram(), "pressure": pressure(), "apps": rows, "on": self.on(),
                "can": sysfs.p(RECLAIMABLE).exists(), "last": self.last, "guard": guard()}
