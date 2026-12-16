"""Switching processor cores off and on, and how busy each thread is.

Linux already spreads threads over every core that is on. What it cannot do is split one busy thread, so a game with
two heavy threads will show two busy cores however many there are.
"""
from __future__ import annotations

import json

from .. import sysfs

CPU = "/sys/devices/system/cpu"
TOPOLOGY = "/var/lib/surface-companion/cpu-topology.json"    # an offline CPU no longer says which core it is on
_last: dict[str, tuple[int, int]] = {}


def _cpus() -> list[int]:
    return sorted(int(d.name[3:]) for d in sysfs.glob(f"{CPU}/cpu[0-9]*"))


def _online(n: int) -> bool:
    return sysfs.read(f"{CPU}/cpu{n}/online") != "0"           # cpu0 has no switch: it is always on


def _read_topology() -> list[list[int]]:
    cores: dict[tuple[int, int], list[int]] = {}
    for n in _cpus():
        core = sysfs.read_int(f"{CPU}/cpu{n}/topology/core_id")
        if core is None:
            return []
        package = sysfs.read_int(f"{CPU}/cpu{n}/topology/physical_package_id") or 0
        cores.setdefault((package, core), []).append(n)
    return sorted(cores.values())


def topology() -> list[list[int]]:
    """One list of thread numbers per physical core, the first core being the one with cpu0."""
    if all(_online(n) for n in _cpus()):
        return _read_topology()
    try:
        return json.loads(sysfs.p(TOPOLOGY).read_text())
    except (OSError, ValueError):
        return []


def state() -> dict:
    cores = topology()
    if not cores:
        return {"supported": False}
    on = [c for c in cores if any(map(_online, c))]
    return {"supported": True, "cores": len(cores), "on": len(on), "threads": sum(map(len, cores)),
            "smt_possible": any(len(c) > 1 for c in cores),
            "smt": any(all(map(_online, c)) for c in on if len(c) > 1)}


def set_cores(count: int, smt: bool) -> None:
    for n in _cpus():                                         # all on first, so every CPU says where it belongs
        if not _online(n):
            sysfs.write(f"{CPU}/cpu{n}/online", 1)
    cores = _read_topology()
    if not cores:
        raise RuntimeError("This kernel doesn't describe the processor's cores")
    if not 1 <= count <= len(cores):
        raise ValueError(f"Choose between 1 and {len(cores)} cores")
    sysfs.p(TOPOLOGY).parent.mkdir(parents=True, exist_ok=True)
    sysfs.p(TOPOLOGY).write_text(json.dumps(cores))
    for index, threads in enumerate(cores):
        for position, n in enumerate(threads):
            keep = index < count and (smt or position == 0)
            if not keep and n != 0:
                sysfs.write(f"{CPU}/cpu{n}/online", 0)


def load() -> list[int]:
    """Percent busy of each running thread since the previous call (empty the first time)."""
    out, now = [], {}
    for line in (sysfs.read("/proc/stat", "") or "").splitlines():
        name, *fields = line.split()
        if not (name.startswith("cpu") and name[3:].isdigit()):
            continue
        values = [int(x) for x in fields[:8]]
        total, idle = sum(values), values[3] + values[4]
        now[name] = (total, idle)
        if name in _last and total > _last[name][0]:
            span = total - _last[name][0]
            out.append(round(100 * (span - (idle - _last[name][1])) / span))
    _last.clear()
    _last.update(now)
    return out
