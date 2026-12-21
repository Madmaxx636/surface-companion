"""Short CPU and graphics stress test with a temperature safety stop.

Loads every CPU core, the built-in Intel graphics or the separate NVIDIA chip (or any mix) for a few seconds and watches
clock speed, temperature, power, fan and thermal throttling. It stops at once if anything gets too hot. It tells you
whether the machine holds its speed under load, which is what the performance profile, power limits and cooling are for.
The graphics load itself is started by the app in your session (see gpuburn.py); this module only watches it. Memory
is not stressed.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import Callable

from . import sysfs
from .hw import battery, clocks, gpu as gpumod, thermal

ABORT_C = 95.0
GPU_ABORT_C = 92.0
RAPL = "/sys/class/powercap/intel-rapl:0"
MIN_BATTERY = 15
BURN = "x = 1\nwhile True:\n    x = (x * 1103515245 + 12345) % 2147483648\n"


def spawn_burners(n: int | None = None) -> list[subprocess.Popen]:
    n = n or os.cpu_count() or 1
    return [subprocess.Popen([sys.executable, "-I", "-c", BURN], preexec_fn=lambda: os.nice(10),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(n)]


class _Watts:
    """Package power in watts from the CPU's energy counter, between one call and the next."""
    def __init__(self):
        self.last: tuple[float, int] | None = None

    def read(self) -> float | None:
        uj = sysfs.read_int(f"{RAPL}/energy_uj")
        if uj is None:
            return None
        now, prev, self.last = time.monotonic(), self.last, (time.monotonic(), uj)
        if not prev or now <= prev[0]:
            return None
        delta = uj - prev[1]
        if delta < 0:                                     # the counter wrapped around
            delta += sysfs.read_int(f"{RAPL}/max_energy_range_uj") or 0
        return round(delta / 1e6 / (now - prev[0]), 1) if delta > 0 else None


_meter = _Watts()


def sample(gpu: str = "") -> dict:
    th = thermal.state()
    cpu = next((t for t in th["temps"] if t["label"] == "CPU"), th["temps"][0] if th["temps"] else None)
    c = clocks.cpu()
    out = {"temp": cpu["celsius"] if cpu else None, "clock": c["avg_mhz"] if c else None,
           "throttle": th["throttle"]["level"], "fan": th["fans"][0]["rpm"] if th["fans"] else None,
           "watts": _meter.read()}
    if gpu == "intel":
        g = gpumod.intel()
        out.update(gpu_mhz=g.get("mhz"), gpu_max=g.get("max_mhz"), gpu_reasons=g.get("reasons") or [])
    elif gpu == "nvidia":
        g = gpumod.nvidia()
        out.update(gpu_mhz=g.get("mhz"), gpu_max=g.get("max_mhz"), gpu_temp=g.get("temp"), gpu_watts=g.get("watts"),
                   gpu_reasons=g.get("reasons") or [])
    return out


def precheck() -> str | None:
    b = battery.state()
    if b.get("present") and b.get("status") == "Discharging" and (b.get("percent") or 100) < MIN_BATTERY:
        return f"The battery is at {b['percent']}%. Plug in before running the stress test."
    return None


def _gpu_verdict(samples: list[dict], which: str) -> tuple[str, str, dict]:
    """(status, sentence, numbers) for the graphics chip, from the samples taken while it was loaded."""
    name = "NVIDIA graphics" if which == "nvidia" else "Intel graphics"
    mhz = [x["gpu_mhz"] for x in samples if x.get("gpu_mhz")]
    if not mhz:
        return "skip", f"The {name} clock could not be read, so its result is unknown.", {}
    top = max((x.get("gpu_max") or 0 for x in samples), default=0) or max(mhz)
    late = mhz[-max(1, len(mhz) // 3):]
    avg_late = sum(late) / len(late)
    bad = sorted({r for x in samples for r in (x.get("gpu_reasons") or [])
                  if any(k in r for k in ("Temperature", "Hardware slowdown", "Power brake", "Thermal alert"))})
    temps = [x["gpu_temp"] for x in samples if x.get("gpu_temp") is not None]
    watts = [x["gpu_watts"] for x in samples if x.get("gpu_watts") is not None]
    nums = {"gpu_mhz_start": mhz[0], "gpu_mhz_end": late[-1], "gpu_mhz_max": top,
            "gpu_peak_temp": max(temps) if temps else None, "gpu_peak_watts": max(watts) if watts else None}
    extra = (f", peak {max(temps):.0f} °C" if temps else "") + (f", up to {max(watts):.0f} W" if watts else "")
    if bad or avg_late < top * 0.75:
        why = f" ({', '.join(bad)})" if bad else ""
        return "warn", (f"The {name} slowed down under load{why}: about {avg_late:.0f} MHz of a possible {top:.0f}"
                        f"{extra}."), nums
    return "ok", f"The {name} held about {avg_late:.0f} MHz of a possible {top:.0f}{extra}.", nums


def run(seconds: int, log: Callable[[str], None], spawn=spawn_burners, take=None, sleep=time.sleep,
        abort_c: float = ABORT_C, stop: Callable[[], bool] = lambda: False, cpu: bool = True, gpu: str = "") -> dict:
    """Watch the machine for `seconds` while the CPU (and the graphics chip `gpu`: "intel" or "nvidia") is loaded."""
    if not 5 <= seconds <= 300:
        raise ValueError("The stress test runs between 5 and 300 seconds")
    if not cpu and not gpu:
        raise ValueError("Pick the CPU, the graphics chip, or both")
    if gpu not in ("", "intel", "nvidia"):
        raise ValueError("The graphics chip is intel or nvidia")
    problem = precheck()
    if problem:
        raise RuntimeError(problem)
    take = take or (lambda: sample(gpu))
    base = take()
    log(f"Idle: {base['temp']} °C, {base['clock']} MHz" if base["temp"] is not None else "Idle sample taken")
    procs = []
    samples: list[dict] = []
    aborted = ""
    try:
        procs = spawn() if cpu else []
        what = " and ".join(([f"{len(procs)} CPU threads"] if cpu else []) + ([f"the {gpu.title()} graphics"] if gpu else []))
        log(f"Loading {what} for {seconds} s. Stops automatically above {abort_c:.0f} °C.")
        for t in range(1, seconds + 1):
            sleep(1)
            if stop():
                aborted = "Stopped by you."
                break
            s = take()
            samples.append(s)
            fan = f", fan {s['fan']} RPM" if s["fan"] else ""
            watts = f", {s['watts']:.0f} W" if s.get("watts") else ""
            line = f"{t:>3}s  {s['temp']} °C  {s['clock']} MHz  throttle {s['throttle']}{watts}{fan}"
            if gpu:
                line += f"  | GPU {s.get('gpu_mhz')} MHz" + (f" {s['gpu_temp']:.0f} °C" if s.get("gpu_temp") is not None else "")
            log(line)
            if s["temp"] is not None and s["temp"] >= abort_c:
                aborted = f"Stopped early: the CPU reached {s['temp']:.0f} °C."
                break
            if s.get("gpu_temp") is not None and s["gpu_temp"] >= GPU_ABORT_C:
                aborted = f"Stopped early: the graphics chip reached {s['gpu_temp']:.0f} °C."
                break
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=3)
            except Exception:  # noqa: BLE001
                p.kill()
    temps = [s["temp"] for s in samples if s["temp"] is not None]
    clk = [s["clock"] for s in samples if s["clock"] is not None]
    watts = [s["watts"] for s in samples if s.get("watts")]
    peak = max(temps) if temps else None
    throttled = any(s["throttle"] for s in samples)
    first, last = (clk[0], clk[-1]) if clk else (None, None)
    avg_late = sum(clk[-max(1, len(clk) // 3):]) / max(1, len(clk[-max(1, len(clk) // 3):])) if clk else None
    drop = bool(cpu and first and avg_late and avg_late < first * 0.7)
    gpu_status, gpu_text, gpu_nums = _gpu_verdict(samples, gpu) if gpu and samples else ("ok", "", {})
    power = f" Package power up to {max(watts):.0f} W." if watts else ""
    if aborted and aborted.startswith("Stopped early"):
        status, summary = "fail", aborted + " Check the vents and the performance profile."
    elif aborted:
        status, summary = "skip", aborted
    elif cpu and (throttled or drop):
        status = "warn"
        summary = ("The CPU slowed down under load" + (f" (from {first / 1000:.1f} GHz to about {avg_late / 1000:.1f} GHz)" if drop else "")
                   + (", thermal throttling was active" if throttled else "") + f". Peak {peak:.0f} °C." if peak is not None else ".")
    elif cpu:
        status = "ok"
        summary = (f"Held about {sum(clk) / len(clk) / 1000:.1f} GHz for {len(samples)} s with no throttling, peak {peak:.0f} °C."
                   if clk and peak is not None else f"Completed {len(samples)} s with no throttling.")
    else:
        status, summary = "ok", f"Completed {len(samples)} s, peak {peak:.0f} °C." if peak is not None else f"Completed {len(samples)} s."
    if gpu and gpu_text and not aborted:
        summary += " " + gpu_text
        if gpu_status == "warn" and status == "ok":
            status = "warn"
    if not aborted and watts:
        summary += power
    return {"status": status, "summary": summary, "peak_temp": peak, "clock_start": first, "clock_end": last,
            "throttled": throttled, "seconds": len(samples), "idle_temp": base["temp"],
            "peak_watts": max(watts) if watts else None, "cpu": cpu, "gpu": gpu, **gpu_nums}
