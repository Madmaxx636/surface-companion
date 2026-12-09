"""The service's timer and wake handlers run outside any request, so a mistake in them only shows in the journal."""
from types import SimpleNamespace

from surface_companion import sysfs
from surface_companion.daemon import service


def _daemon(done):
    d = service.Daemon.__new__(service.Daemon)
    d.settings = SimpleNamespace(reapply=lambda: done.append("reapply") or [], tick_all=lambda: done.append("tick"))
    return d


def test_wake_starts_an_update_check_and_restores_settings(monkeypatch):
    done = []
    monkeypatch.setattr(sysfs, "run", lambda argv, **kw: done.append(argv[-1]))
    _daemon(done).on_login1(None, "", "", "", "PrepareForSleep", SimpleNamespace(unpack=lambda: (False,)))
    assert "surface-companion-update.service" in done and "reapply" in done


def test_tick_holds_the_thermal_limits_every_ten_seconds(monkeypatch):
    done = []
    monkeypatch.setattr(service.throttle, "apply", lambda: done.append("limits"))
    monkeypatch.setattr(service.throttle, "hold_temperature", lambda: None)
    d = _daemon(done)
    for _ in range(21):
        assert d._tick() is True
    assert done.count("limits") == 3
