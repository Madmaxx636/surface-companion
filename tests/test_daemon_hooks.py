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


def test_a_fix_that_waits_for_the_person_is_not_recorded_as_failed(root, monkeypatch):
    import pytest
    from surface_companion import actions, fixes
    from surface_companion.fixes import auto
    from surface_companion.fixes.base import Fix, WaitingForUser

    def needs_restart(ctx, log):
        raise WaitingForUser("Restart and enrol the key.")
    fake = Fix("waits", "Waits", "Needs a key.", "Power", "http://x", "optional", applies=lambda c: True,
               detect=lambda c: "available", apply=needs_restart, revert=lambda c, l: None)
    monkeypatch.setattr(fixes, "get", lambda i: fake)
    monkeypatch.setattr(fixes, "conflict_for", lambda i, c: "")
    act = actions.build(actions.Settings(path=root / "s.json"))["apply_fix"]
    with pytest.raises(WaitingForUser):
        act.fn({"id": "waits"}, lambda l: None)
    st = auto.load(auto.system_state_path())
    assert st["failures"] == {} and st["history"][-1]["event"] == "waiting" and "waits" not in st["applied"]


def test_the_apps_own_update_runs_outside_the_service(monkeypatch, root):
    """Updating the app restarts the service, which would kill an apt started from it half way through."""
    from surface_companion import actions
    from test_pkg_fixes import mkdistro
    ran, planned = [], []
    monkeypatch.setattr(actions, "get_distro", lambda: mkdistro("ubuntu", "debian"))
    monkeypatch.setattr(actions.planner, "run_plan", lambda plan, log, dry_run=False: planned.append(plan.steps[0].argv) or True)
    monkeypatch.setattr(actions.planner, "_stream", lambda argv, log, cwd=None: ran.append(argv) or 0)
    act = actions.build(actions.Settings(path=root / "s.json"))["apply_updates"]
    said = act.fn({"pkgs": ["surface-companion", "iptsd"]}, lambda line: None)
    assert planned == [["apt-get", "install", "-y", "--only-upgrade", "iptsd"]]
    assert ran[0][0] == "systemd-run" and ran[0][-1] == "surface-companion" and "iptsd" not in ran[0]
    assert "reopens" in said
    planned.clear()
    act.fn({"pkgs": ["surface-companion"]}, lambda line: None)          # nothing else: no empty apt run
    assert planned == [] and len(ran) == 2
