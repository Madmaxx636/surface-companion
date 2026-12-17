"""Live readings for the Tuning page, and the one opt-in NVIDIA clock offset.

Nothing here wakes a sleeping GPU just to look at it. The offset is only ever written when the user asks for it:
no value is chosen automatically, because every chip differs and a bad one crashes.
"""
from __future__ import annotations

import ctypes

from .. import sysfs
from . import book

RAPL = "/sys/class/powercap/intel-rapl:0"
STEP, LIMIT = 15, 150                 # MHz: the size of one step, and the most this app will ever add or take away
REASONS = ((0x1, "Idle"), (0x2, "Application clock setting"), (0x4, "Power limit"), (0x8, "Hardware slowdown"),
           (0x10, "Sync boost"), (0x20, "Temperature (software)"), (0x40, "Temperature (hardware)"),
           (0x80, "Power brake"), (0x100, "Display clock setting"))


def rapl() -> dict:
    out = {}
    for n, name in ((0, "pl1"), (1, "pl2")):
        uw = sysfs.read_int(f"{RAPL}/constraint_{n}_power_limit_uw")
        out[name] = None if uw is None else round(uw / 1e6, 1)
    return out


def awake() -> bool:
    g = book.dgpu()
    return bool(g) and g.get("runtime_status") in ("active", None)


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def nvidia() -> dict:
    g = book.dgpu()
    if not g:
        return {"present": False}
    out = {"present": True, "awake": awake()}
    if not out["awake"] or not sysfs.have("nvidia-smi"):
        return out
    r = sysfs.run(["nvidia-smi", "--query-gpu=clocks.gr,clocks.max.gr,temperature.gpu,power.draw,"
                   "clocks_throttle_reasons.active", "--format=csv,noheader,nounits"], timeout=5)
    cells = [c.strip() for c in (r.stdout.strip().splitlines() or [""])[0].split(",")]
    if r.returncode or len(cells) != 5:
        return out
    out.update(zip(("mhz", "max_mhz", "temp", "watts"), map(_number, cells[:4])))
    try:
        mask = int(cells[4], 16)
        out["reasons"] = [name for bit, name in REASONS if mask & bit]
    except ValueError:
        pass
    return out


# ------------------------------------------------------------------ the built-in Intel graphics

INTEL_REASONS = (("pl1", "Sustained power limit (PL1)"), ("pl2", "Burst power limit (PL2)"),
                 ("pl4", "Current limit (PL4)"), ("thermal", "Temperature"), ("prochot", "Thermal alert (PROCHOT)"),
                 ("ratl", "Running-average temperature limit"), ("vr_tdc", "Voltage regulator current limit"),
                 ("vr_thermalert", "Voltage regulator temperature"))


def intel() -> dict:
    """The built-in Intel graphics: its clock now, the most it may run at, and what is holding it back."""
    for card in sysfs.glob("/sys/class/drm/card[0-9]"):
        if sysfs.read(card / "device/vendor") != "0x8086" or sysfs.read_int(card / "gt_act_freq_mhz") is None:
            continue
        out = {"present": True, "mhz": sysfs.read_int(card / "gt_act_freq_mhz"),
               "max_mhz": sysfs.read_int(card / "gt_max_freq_mhz")}
        folder = card / "gt/gt0"
        reasons = [label for key, label in INTEL_REASONS if sysfs.read_int(folder / f"throttle_reason_{key}") == 1]
        if sysfs.read(folder / "throttle_reason_status") is not None:
            out["reasons"] = reasons
        return out
    return {"present": False}


# ------------------------------------------------------------------ clock offset (NVML)

def _load():
    return ctypes.CDLL("libnvidia-ml.so.1")


class _Device:
    def __enter__(self):
        self.lib = _load()
        if self.lib.nvmlInit_v2():
            raise OSError("NVML did not start")
        self.handle = ctypes.c_void_p()
        if self.lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(self.handle)):
            self.lib.nvmlShutdown()
            raise OSError("NVML found no GPU")
        return self

    def __exit__(self, *exc):
        self.lib.nvmlShutdown()


def offset_state() -> dict:
    if not awake():
        return {"supported": False}
    try:
        with _Device() as d:
            now, low, high = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
            if (d.lib.nvmlDeviceGetGpcClkVfOffset(d.handle, ctypes.byref(now))
                    or d.lib.nvmlDeviceGetGpcClkMinMaxVfOffset(d.handle, ctypes.byref(low), ctypes.byref(high))):
                return {"supported": False}
    except (OSError, AttributeError):
        return {"supported": False}
    low_ok, high_ok = max(low.value, -LIMIT), min(high.value, LIMIT)
    if low_ok >= high_ok:
        return {"supported": False}
    return {"supported": True, "offset": now.value, "min": low_ok, "max": high_ok, "step": STEP}


def set_offset(mhz: int) -> None:
    st = offset_state()
    if not st["supported"]:
        raise RuntimeError("This GPU or driver does not allow a clock offset, or the GPU is asleep")
    if mhz % STEP or not st["min"] <= mhz <= st["max"]:
        raise ValueError(f"Choose a step of {STEP} MHz between {st['min']} and {st['max']}")
    with _Device() as d:
        code = d.lib.nvmlDeviceSetGpcClkVfOffset(d.handle, ctypes.c_int(mhz))
    if code:
        raise RuntimeError(f"The driver refused the offset (NVML error {code})")
