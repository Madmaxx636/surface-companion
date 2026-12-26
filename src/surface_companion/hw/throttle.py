"""Thermal limits for Intel Surfaces: the temperature the CPU throttles at, its power limits, and turbo.

By default this only lowers them: the firmware's own values are recorded each boot before anything is written, and
every setting is clamped to them, so the worst a setting can do is make the machine slower.

There is one setting for the charger, one for the battery and, on computers that can tell they are being used as a
tablet, one for that. Left on Default, the tablet one means "whatever the power source says".

The power limits (not the temperature) can be raised past the firmware's, as an opt-in per power source: the "Max
performance" preset, or a custom setting with "raise" on. Even then they stop at CEILING, and the throttle temperature
never goes above the firmware's, so the CPU's own thermal protection is untouched. The service re-checks every few
seconds because thermald, the firmware or a resume can put other values back; that also follows plugging in.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .. import automation, records, sysfs
from . import posture

PRESETS = {"default": "Default", "balanced": "Balanced", "cool": "Cool", "quiet": "Quiet", "max": "Max performance",
           "custom": "Custom"}
# The most the power limits can be raised to, in watts: sustained and burst. A machine whose firmware already uses more
# keeps its own. The i7-8650U's configurable TDP-up is 25 W.
CEILING = {"pl1": 28, "pl2": 40, "window": 56}
MIN_WINDOW = 1
#          °C below factory, share of factory sustained power, share of burst power, turbo
_SHAPE = {"balanced": (5, 0.80, 0.70, True), "cool": (12, 0.60, 0.45, True), "quiet": (18, 0.40, 0.30, False)}
SOURCES = ("ac", "battery", "tablet")
MIN_TEMP, MIN_WATTS = 60, 5
MAX_PERF = "/sys/devices/system/cpu/intel_pstate/max_perf_pct"
MIN_PERF = 30
NO_TURBO = "/sys/devices/system/cpu/intel_pstate/no_turbo"


def state_path() -> Path:
    return Path(os.environ.get("SC_STATE_DIR", "/var/lib/surface-companion")) / "throttle.json"


def load() -> dict:
    s = {**{source: {"preset": "default"} for source in SOURCES}, "factory": None, "boot": None, "changed": False}
    try:
        saved = json.loads(state_path().read_text())
    except (OSError, ValueError):
        return s
    if not isinstance(saved, dict):
        return s

    def numbers(values) -> bool:
        return all(v is None or records.number(v) for v in values)
    for source in SOURCES:
        setting = saved.get(source)
        if isinstance(setting, dict) and setting.get("preset") in list(PRESETS) \
                and numbers(setting[k] for k in ("temp", "pl1", "pl2", "window") if k in setting):
            s[source] = setting
    fac = saved.get("factory")
    if isinstance(fac, dict) and {"offset", "files", "no_turbo"} <= set(fac) and isinstance(fac["files"], dict) \
            and isinstance(fac.get("windows") or {}, dict) \
            and numbers([fac["offset"], fac["no_turbo"], *fac["files"].values(), *(fac.get("windows") or {}).values()]):
        s.update(factory=fac, boot=saved.get("boot"), changed=saved.get("changed") is True)
    if records.number(saved.get("perf_cap"), 1, 100):
        s["perf_cap"] = int(saved["perf_cap"])
    return s


def save(s: dict) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1))
    os.chmod(tmp, 0o644)
    os.replace(tmp, p)


# ------------------------------------------------------------------ hardware

def _tcc() -> Path | None:
    return next((c / "cur_state" for c in sysfs.glob("/sys/class/thermal/cooling_device*")
                 if sysfs.read(c / "type") == "TCC Offset"), None)


def _tjmax() -> int:
    for h in sysfs.glob("/sys/class/hwmon/hwmon*"):
        if sysfs.read(h / "name") == "coretemp":
            v = sysfs.read_int(h / "temp1_crit")
            if v:
                return v // 1000
    return 100


def _limits() -> dict[str, list[str]]:
    """{"pl1": [files], "pl2": [files]} across the package power domains (there is often a second, MMIO one)."""
    out: dict[str, list[str]] = {"pl1": [], "pl2": []}
    for d in sysfs.glob("/sys/class/powercap/intel-rapl*:*"):
        if not (sysfs.read(d / "name") or "").startswith("package"):
            continue
        for i in (0, 1):
            kind = {"long_term": "pl1", "short_term": "pl2"}.get(sysfs.read(d / f"constraint_{i}_name"))
            if kind and sysfs.read_int(d / f"constraint_{i}_power_limit_uw"):
                out[kind].append(str(d / f"constraint_{i}_power_limit_uw"))
    return out


def _windows() -> list[str]:
    """The sustained limit's time window (how long the CPU may boost above it, in microseconds), in each power domain."""
    out = []
    for d in sysfs.glob("/sys/class/powercap/intel-rapl*:*"):
        if not (sysfs.read(d / "name") or "").startswith("package"):
            continue
        for i in (0, 1):
            if sysfs.read(d / f"constraint_{i}_name") == "long_term" and sysfs.read_int(d / f"constraint_{i}_time_window_us"):
                out.append(str(d / f"constraint_{i}_time_window_us"))
    return out


def _read_hardware() -> dict:
    tcc = _tcc()
    lim = _limits()
    return {"offset": sysfs.read_int(tcc) if tcc else None,
            "files": {f: sysfs.read_int(f) for kind in lim.values() for f in kind},
            "windows": {f: sysfs.read_int(f) for f in _windows()},
            "no_turbo": sysfs.read_int(NO_TURBO)}


def supported() -> bool:
    return _tcc() is not None or any(_limits().values())


def _boot_id() -> str:
    return sysfs.read("/proc/sys/kernel/random/boot_id", "") or ""


def factory(s: dict) -> dict:
    """The firmware's values for this boot, recording them first if this boot hasn't been seen."""
    if s["factory"] is None or s["boot"] != _boot_id():
        s.update(factory=_read_hardware(), boot=_boot_id(), changed=False)
        save(s)
    return s["factory"]


def _watts(fac: dict, files: list[str]) -> int | None:
    values = [fac["files"][f] for f in files if fac["files"].get(f)]
    return round(max(values) / 1_000_000) if values else None


def ranges(fac: dict) -> dict:
    lim = _limits()
    temp = None if fac["offset"] is None else _tjmax() - fac["offset"]
    out = {"temp": temp, "pl1": _watts(fac, lim["pl1"]), "pl2": _watts(fac, lim["pl2"]),
           "turbo": None if fac["no_turbo"] is None else not fac["no_turbo"]}
    win = [v for v in (fac.get("windows") or {}).values() if v]
    if win:                                                  # only machines that have one show it
        out["window"] = max(MIN_WINDOW, round(max(win) / 1_000_000))
    return out


def ceiling(top: dict) -> dict:
    """How high each power limit may go when raising is allowed: the ceiling, or the firmware's own if that is higher."""
    return {k: None if top[k] is None else max(top[k], CEILING[k]) for k in ("pl1", "pl2", "window") if k in top}


def raises(setting: dict) -> bool:
    return setting.get("preset") == "max" or (setting.get("preset") == "custom" and bool(setting.get("raise")))


def resolve(setting: dict, top: dict) -> dict:
    """A preset or custom setting as numbers: never above the factory's, except the power limits when raising is on."""
    preset = setting.get("preset", "default")
    if preset == "default":
        return dict(top)
    cap = {**top, **ceiling(top)} if raises(setting) else top
    win = top.get("window")
    if preset == "max":
        want = {"temp": top["temp"], "pl1": cap["pl1"], "pl2": cap["pl2"], "turbo": True, "window": cap.get("window")}
    elif preset == "custom":
        want = {k: setting.get(k, top[k]) for k in ("temp", "pl1", "pl2", "turbo")}
        want["window"] = setting.get("window", win)
    else:
        below, a, b, turbo = _SHAPE[preset]
        want = {"temp": top["temp"] and top["temp"] - below, "pl1": top["pl1"] and round(top["pl1"] * a),
                "pl2": top["pl2"] and round(top["pl2"] * b), "turbo": turbo, "window": win}

    def clamp(v, lo, hi):
        return None if hi is None else max(min(lo, hi), min(int(v), hi))
    out = {"temp": clamp(want["temp"], MIN_TEMP, top["temp"]), "pl1": clamp(want["pl1"], MIN_WATTS, cap["pl1"])}
    out["pl2"] = clamp(want["pl2"], out["pl1"] or MIN_WATTS, cap["pl2"])
    out["turbo"] = None if top["turbo"] is None else bool(want["turbo"]) and top["turbo"]
    if win is not None:
        out["window"] = clamp(want["window"] if want["window"] is not None else win, MIN_WINDOW, cap["window"])
    return out


def _put(path, value, errors: list[str]) -> None:
    if sysfs.read_int(path) == value:
        return
    try:
        sysfs.write(path, value)
    except OSError as e:
        errors.append(f"{path}: {e.strerror or e}")


def power_source() -> str:
    return "battery" if automation.on_ac() is False else "ac"


def current_source(s: dict | None = None) -> str:
    """Which setting counts now: the tablet one while used as a tablet, if it is set to anything."""
    s = s or load()
    if s["tablet"].get("preset") != "default" and posture.tablet_mode():
        return "tablet"
    return power_source()


def _cpu_temp() -> float | None:
    for h in sysfs.glob("/sys/class/hwmon/hwmon*"):
        if sysfs.read(h / "name") == "coretemp":
            v = sysfs.read_int(h / "temp1_input")
            return None if v is None else v / 1000
    return None


def hold_temperature() -> None:
    """Some Surfaces accept the throttle temperature and then ignore it, so enforce it here: over the limit, lower
    the CPU's top speed a step; comfortably under, give it back. Called every couple of seconds. On Default it only
    undoes its own cap."""
    now = sysfs.read_int(MAX_PERF)
    if now is None:
        return
    s = load()
    ours = s.get("perf_cap")
    setting = s[current_source(s)]
    if setting.get("preset") == "default":
        if ours:
            sysfs.write(MAX_PERF, 100)
            s["perf_cap"] = None
            save(s)
        return
    temp = _cpu_temp()
    if temp is None or not supported():
        return
    limit = resolve(setting, ranges(factory(s)))["temp"]
    if limit is None:
        return
    new = now
    if temp > limit:
        new = max(MIN_PERF, now - (10 if temp > limit + 5 else 4))
    elif temp < limit - 4 and ours:
        new = min(100, now + 3)
    if new != now:
        sysfs.write(MAX_PERF, new)
        s = load()
        s["perf_cap"] = new if new < 100 else None
        save(s)


def apply(source: str | None = None) -> list[str]:
    """Write the setting for the current power source. Returns what couldn't be written. Does nothing at all while
    both sources are on Default and nothing was changed this boot."""
    if not supported():
        return []
    s = load()
    wanted = s[source or current_source(s)]
    if all(s[k].get("preset") == "default" for k in SOURCES) and not (s["changed"] and s["boot"] == _boot_id()):
        return []
    fac = factory(s)
    top = ranges(fac)
    v = resolve(wanted, top)
    errors: list[str] = []
    if wanted.get("preset") == "default":
        for f, value in fac["files"].items():
            _put(f, value, errors)
        for f, value in (fac.get("windows") or {}).items():
            _put(f, value, errors)
        if fac["offset"] is not None:
            _put(_tcc(), fac["offset"], errors)
        if fac["no_turbo"] is not None:
            _put(NO_TURBO, fac["no_turbo"], errors)
    else:
        if v["temp"] is not None:
            _put(_tcc(), _tjmax() - v["temp"], errors)
        cap = ceiling(top) if raises(wanted) else {}
        for kind, files in _limits().items():
            for f in files:
                if v[kind] is not None and fac["files"].get(f):
                    hi = max(fac["files"][f], (cap.get(kind) or 0) * 1_000_000)
                    _put(f, min(v[kind] * 1_000_000, hi), errors)
        for f, original in (fac.get("windows") or {}).items():      # the boost time: lengthened only when raising is allowed
            if v.get("window") is not None and original:
                now = sysfs.read_int(f)
                if now is not None and round(now / 1_000_000) == v["window"]:
                    continue                      # the hardware rounds the time it was given: already the wanted second
                hi = max(original, (cap.get("window") or 0) * 1_000_000)
                _put(f, min(v["window"] * 1_000_000, hi), errors)
        if v["turbo"] is not None:
            _put(NO_TURBO, 0 if v["turbo"] else 1, errors)
    if not s["changed"]:
        s["changed"] = True
        save(s)
    return errors


def configure(source: str, setting: dict) -> None:
    if source not in SOURCES or setting.get("preset") not in PRESETS:
        raise ValueError("Unknown power source or preset")
    if not supported():
        raise RuntimeError("This device doesn't let Linux change its thermal limits")
    s = load()
    factory(s)                      # record the firmware's values before the first write
    s[source] = {k: setting[k] for k in ("preset", "temp", "pl1", "pl2", "window", "turbo", "raise") if k in setting}
    s["changed"] = True
    save(s)
    errors = apply()
    if errors:
        raise RuntimeError("Some limits couldn't be changed: " + "; ".join(errors))


def state() -> dict:
    if not supported():
        return {"supported": False}
    s = load()
    fac = s["factory"] if s["factory"] and s["boot"] == _boot_id() else _read_hardware()
    top = ranges(fac)
    tablet = posture.tablet_mode()
    return {"supported": True, "factory": top, "ceiling": ceiling(top), "source": current_source(s), "presets": PRESETS,
            "power_source": power_source(), "tablet": None if tablet is None else {"now": tablet},
            "settings": {k: s[k] for k in SOURCES},
            "values": {k: resolve(s[k], top) for k in SOURCES},
            "now": ranges(_read_hardware())}
