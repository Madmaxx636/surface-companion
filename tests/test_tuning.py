import subprocess

import pytest
from conftest import put

from surface_companion import actions, sysfs
from surface_companion.hw import gpu

PCI = "/sys/bus/pci/devices/0000:01:00.0"


def card(root, status):
    for name, value in (("vendor", "0x10de"), ("class", "0x030200"), ("power/runtime_status", status)):
        put(root, f"{PCI}/{name}", value)


def test_a_sleeping_gpu_is_not_woken(root, monkeypatch):
    card(root, "suspended")
    monkeypatch.setattr(sysfs, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("queried")))
    assert gpu.nvidia() == {"present": True, "awake": False} and gpu.offset_state() == {"supported": False}


def test_readings_and_throttle_reasons(root, monkeypatch):
    card(root, "active")
    put(root, gpu.RAPL + "/constraint_0_power_limit_uw", "15000000")
    monkeypatch.setattr(sysfs, "have", lambda c: True)
    monkeypatch.setattr(sysfs, "run", lambda argv, **k: subprocess.CompletedProcess(
        argv, 0, "1493, 1911, 71, 38.5, 0x0000000000000024\n", ""))
    r = gpu.nvidia()
    assert (r["mhz"], r["max_mhz"], r["temp"], r["watts"]) == (1493, 1911, 71, 38.5)
    assert r["reasons"] == ["Power limit", "Temperature (software)"] and gpu.rapl() == {"pl1": 15.0, "pl2": None}


def test_offset_only_in_steps_inside_the_range(monkeypatch):
    monkeypatch.setattr(gpu, "offset_state", lambda: {"supported": True, "offset": 0, "min": -150, "max": 150})
    for bad in (7, 165, -300):
        with pytest.raises(ValueError):
            gpu.set_offset(bad)


def test_offset_is_saved_only_when_set_and_forgotten_on_reset(root, monkeypatch):
    done = []
    monkeypatch.setattr(gpu, "set_offset", done.append)
    s = actions.Settings(path=root / "s.json")
    a = actions.build(s)["set_gpu_offset"]
    assert a.polkit == actions.POLKIT_ADMIN and "gpu_offset" not in s.data
    a.fn({"offset": 30})
    assert s.data["gpu_offset"] == 30
    a.fn({"offset": 0})
    assert "gpu_offset" not in s.data and done == [30, 0]
    with pytest.raises(ValueError):
        a.fn({"offset": "30"})
