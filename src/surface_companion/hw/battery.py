"""Battery health and charge limit.

Some Surfaces have more than one battery (the Surface Book keeps one in the screen and one in the keyboard base),
and the kernel lists each as its own power supply. `state()` reports all of them under "batteries" and a combined
reading in the top-level keys, which is what the rest of the app shows.
"""
from __future__ import annotations

from .. import sysfs


def _bats():
    """Every battery power supply, in a stable order. Accessories' batteries (scope Device) don't count."""
    return sorted((d for d in sysfs.glob("/sys/class/power_supply/*")
                   if sysfs.read(d / "type") == "Battery" and sysfs.read(d / "scope") != "Device"), key=lambda d: d.name)


def _bat():
    b = _bats()
    return b[0] if b else None


def _one(d) -> dict:
    full = sysfs.read_int(d / "energy_full") or sysfs.read_int(d / "charge_full")
    design = sysfs.read_int(d / "energy_full_design") or sysfs.read_int(d / "charge_full_design")
    return {
        "name": d.name,
        "percent": sysfs.read_int(d / "capacity"),
        "status": sysfs.read(d / "status"),
        "health_percent": round(full * 100 / design) if full and design else None,
        "cycles": sysfs.read_int(d / "cycle_count"),
        "charge_limit": sysfs.read_int(d / "charge_control_end_threshold"),   # None when the kernel offers no limit control
        "_full": full or 0, "_design": design or 0,
    }


def _combine(bats: list[dict]) -> dict:
    """One reading for the whole device from several batteries: weighted by capacity, and the most active status."""
    if len(bats) == 1:
        b = bats[0]
        return {k: b[k] for k in ("name", "percent", "status", "health_percent", "cycles", "charge_limit")}
    total = sum(b["_full"] for b in bats)
    pcts = [b["percent"] for b in bats if b["percent"] is not None]
    if total and len(pcts) == len(bats):
        percent = round(sum(b["percent"] * b["_full"] for b in bats) / total)
    else:
        percent = round(sum(pcts) / len(pcts)) if pcts else None
    statuses = [b["status"] for b in bats]
    status = ("Charging" if "Charging" in statuses else "Discharging" if "Discharging" in statuses
              else "Full" if all(s == "Full" for s in statuses) else statuses[0])
    design = sum(b["_design"] for b in bats)
    limits = [b["charge_limit"] for b in bats if b["charge_limit"] is not None]
    return {"name": "+".join(b["name"] for b in bats), "percent": percent, "status": status,
            "health_percent": round(total * 100 / design) if total and design and all(b["_design"] for b in bats) else None,
            "cycles": None,                           # per battery: cycles of different batteries don't add up
            "charge_limit": limits[0] if limits else None}


def state() -> dict:
    ds = _bats()
    if not ds:
        return {"present": False}
    bats = [_one(d) for d in ds]
    out = {"present": True, **_combine(bats)}
    out["batteries"] = [{k: v for k, v in b.items() if not k.startswith("_")} for b in bats]
    return out


def charge_limits() -> list[int]:
    """The limit each battery that supports one has now."""
    found = (sysfs.read_int(d / "charge_control_end_threshold") for d in _bats())
    return [v for v in found if v is not None]


def set_charge_limit(percent: int) -> None:
    """Set the limit on every battery that supports one."""
    targets = [d for d in _bats() if sysfs.p(d / "charge_control_end_threshold").exists()]
    if not targets:
        raise RuntimeError("This battery does not support a charge limit")
    for d in targets:
        sysfs.write(d / "charge_control_end_threshold", max(50, min(100, int(percent))))
