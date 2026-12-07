from types import SimpleNamespace

from conftest import put
from surface_companion import sysfs
from surface_companion.hw import thermal


def _gpu(root, status):
    put(root, "/sys/bus/pci/devices/0000:02:00.0/vendor", "0x10de")
    put(root, "/sys/bus/pci/devices/0000:02:00.0/class", "0x030200")
    put(root, "/sys/bus/pci/devices/0000:02:00.0/power/runtime_status", status)


def _smi(monkeypatch, calls):
    monkeypatch.setattr(sysfs, "have", lambda c: c == "nvidia-smi")

    def run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="61\n")
    monkeypatch.setattr(sysfs, "run", run)


def test_gpu_temp_shown_when_awake(root, monkeypatch):
    calls = []
    _smi(monkeypatch, calls)
    _gpu(root, "active")
    assert {"label": "GPU", "celsius": 61.0, "crit": None} in thermal.state()["temps"]


def test_sleeping_gpu_is_not_woken(root, monkeypatch):
    calls = []
    _smi(monkeypatch, calls)
    _gpu(root, "suspended")
    assert all(t["label"] != "GPU" for t in thermal.state()["temps"])
    assert not calls
