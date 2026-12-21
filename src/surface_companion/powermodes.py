"""Windows-style power modes: "Best power efficiency", "Balanced" and "Best performance", one for when the charger is
plugged in and one for when it is not (Windows: Settings, System, Power, Power mode).

A mode is a small bundle of settings that already exist in this app and in the kernel:
  - the Surface performance profile (the firmware's own fan and power curve),
  - the CPU's energy bias (energy_performance_preference), which is what Windows changes with its modes,
  - the CPU's thermal and power limits preset (never raised past the firmware's own).
Nothing is ever raised past what the firmware allows, so the worst a mode does is make the machine slower.
The service re-applies a mode when the power source changes and after sleep, through AutoProfile.
"""
from __future__ import annotations

from . import sysfs

CPU = "/sys/devices/system/cpu"
SOURCES = ("ac", "battery")
# intel_pstate's "dynamic boost": after a task has been waiting on the disk or a device, the CPU jumps straight to a high
# speed instead of ramping up. On for Best performance, off (the kernel's own default) for the other modes.
DYNAMIC_BOOST = "/sys/devices/system/cpu/intel_pstate/hwp_dynamic_boost"

# id: (name, what it does, profiles to try in order, energy bias to try in order per source, limits preset)
MODES = {
    "efficiency": ("Best power efficiency", "Longest battery life: the CPU favours saving power, the fan stays low.",
                   ("low-power", "quiet", "cool"), {"ac": ("power", "balance_power"), "battery": ("power", "balance_power")}, "cool"),
    "balanced": ("Balanced", "What Windows picks by default: a good mix of speed, noise and battery.",
                 ("balanced",), {"ac": ("balance_performance", "default"), "battery": ("balance_power", "default")}, "default"),
    "performance": ("Best performance", "Full speed, and the CPU boosts the moment something needs it. The fan will be "
                                         "audible and the battery drains faster.",
                    ("performance", "balanced-performance"), {"ac": ("performance",), "battery": ("performance",)}, "default"),
}
DEFAULT = {"ac": "balanced", "battery": "balanced"}


def options() -> list[dict]:
    return [{"id": k, "label": v[0], "hint": v[1]} for k, v in MODES.items()]


def pick(wanted: tuple[str, ...], available: list[str]) -> str | None:
    return next((w for w in wanted if w in available), None)


def epp_available() -> list[str]:
    return (sysfs.read(f"{CPU}/cpu0/cpufreq/energy_performance_available_preferences", "") or "").split()


def set_epp(value: str) -> int:
    """Write the energy bias to every CPU. Returns how many accepted it."""
    done = 0
    for d in sysfs.glob(f"{CPU}/cpu[0-9]*"):
        f = d / "cpufreq/energy_performance_preference"
        if sysfs.p(f).exists():
            try:
                sysfs.write(f, value)
                done += 1
            except OSError:
                pass
    return done


def profile_for(mode: str, choices: list[str]) -> str:
    """The performance profile id this kernel offers for a mode, or "system" when it offers none of them."""
    if mode == "system":
        return "system"
    return pick(MODES[mode][2], choices) or "system"


def set_dynamic_boost(on: bool) -> bool:
    """Turn the CPU's boost-on-demand on or off, where this kernel has it. Returns whether it was written."""
    if not sysfs.p(DYNAMIC_BOOST).exists():
        return False
    try:
        sysfs.write(DYNAMIC_BOOST, 1 if on else 0)
        return True
    except OSError:
        return False


def apply_bias(mode: str, source: str) -> str | None:
    """Set the CPU's energy bias for a mode and power source. Returns the value used, or None if it can't be set."""
    if mode not in MODES:
        return None
    set_dynamic_boost(mode == "performance")
    value = pick(MODES[mode][3][source], epp_available())
    if value and set_epp(value):
        return value
    return None


def validate(modes: dict) -> dict:
    out = {}
    for src in SOURCES:
        m = modes.get(src, "system")
        if m != "system" and m not in MODES:
            raise ValueError(f"Unknown power mode: {m}")
        out[src] = m
    return out
