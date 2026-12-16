"""What each Surface model has, from the linux-surface wiki's "Supported Devices and Features" table.

A model the wiki doesn't list as supported gets only the base set: nothing written for a particular device is ever
applied to hardware it wasn't written for. Which fix belongs to which listed model is decided by the fix itself.
https://github.com/linux-surface/linux-surface/wiki/Supported-Devices-and-Features
"""
from __future__ import annotations

from dataclasses import dataclass

from .device import Device

# Fixes that are safe on any Surface, listed or not.
BASE_FIXES = ("base-packages", "thermald-config", "power-profiles")


@dataclass(frozen=True)
class Profile:
    name: str
    known: bool = True
    iptsd: bool = True             # touch and pen need iptsd (wiki footnote 1)
    perf_modes: bool = True
    dgpu: bool = False             # may have an NVIDIA GPU
    detach: bool = False           # detachable screen (surface-dtx-daemon)


def _p(name, **kw):
    return name, Profile(name, **kw)


PROFILES = dict([
    _p("Surface 3", iptsd=False, perf_modes=False),
    _p("Surface Go", iptsd=False, perf_modes=False), _p("Surface Go 2", iptsd=False, perf_modes=False),
    _p("Surface Go 3", iptsd=False, perf_modes=False), _p("Surface Go 4", iptsd=False, perf_modes=False),
    _p("Surface Pro", iptsd=True),                       # the 2017 Pro (5th gen) reports just "Surface Pro"
    _p("Surface Pro 1", iptsd=False, perf_modes=False), _p("Surface Pro 2", iptsd=False, perf_modes=False),
    _p("Surface Pro 3", iptsd=False, perf_modes=False), _p("Surface Pro 4", perf_modes=False),
    _p("Surface Pro 5"), _p("Surface Pro 6"), _p("Surface Pro 7"), _p("Surface Pro 7+"), _p("Surface Pro 8"),
    _p("Surface Pro 9"), _p("Surface Pro 10"),
    _p("Surface Book", perf_modes=False, dgpu=True, detach=True), _p("Surface Book 2", dgpu=True, detach=True),
    _p("Surface Book 3", dgpu=True, detach=True),
    _p("Surface Laptop Studio", dgpu=True), _p("Surface Laptop Studio 2", dgpu=True),
    _p("Surface Laptop"), _p("Surface Laptop 2"), _p("Surface Laptop 3"), _p("Surface Laptop 4"),
    _p("Surface Laptop 5"), _p("Surface Laptop 6"),
    _p("Surface Laptop Go", iptsd=False), _p("Surface Laptop Go 2", iptsd=False),
    _p("Surface Laptop Go 3", iptsd=False), _p("Surface Laptop SE", iptsd=False, perf_modes=False),
])


def profile(dev: Device) -> Profile:
    for name, p in PROFILES.items():
        if not dev.model_in((name,)):
            continue
        if name == "Surface Pro" and not dev.is_pro_4_or_5:      # other machines called "Surface Pro" (e.g. ARM)
            break
        if dev.cpu_vendor == "amd" and name in ("Surface Laptop 3", "Surface Laptop 4"):
            return Profile(name + " (AMD)", iptsd=False)         # no touch on the AMD models (wiki)
        return p
    return Profile(dev.model or "Unknown device", known=False, iptsd=False, perf_modes=False)


def allowed(fix_id: str, dev: Device) -> bool:
    return fix_id in BASE_FIXES or profile(dev).known
