import pytest
from conftest import put

from surface_companion import actionlog, actions, profiles
from surface_companion.device import Device
from surface_companion.fixes.base import Ctx, Fix, run_fix
from surface_companion.pkg import distro as dist


def ctx(model="Surface Laptop 3", cpu="intel", sku=""):
    return Ctx(Device(vendor="Microsoft Corporation", model=model, sku=sku, cpu_vendor=cpu, is_surface=True),
               dist.Distro(id="ubuntu", family="debian"))


def fix(state, apply):
    return Fix("t", "Test fix", "s", "c", "u", "recommended", applies=lambda c: True,
               detect=lambda c: state["now"], apply=apply)


def test_apply_never_runs_when_check_passes():
    for now in ("applied", "not-needed"):
        def boom(c, log):
            raise AssertionError("applied twice")
        assert run_fix(fix({"now": now}, boom), ctx(), lambda s: None) is False


def test_apply_is_verified():
    state = {"now": "available"}
    assert run_fix(fix(state, lambda c, log: state.update(now="applied")), ctx(), lambda s: None) is True
    with pytest.raises(RuntimeError, match="not in place"):
        run_fix(fix({"now": "available"}, lambda c, log: None), ctx(), lambda s: None)


def test_profiles_follow_the_model_and_sku():
    assert profiles.profile(ctx("Surface Book 2").dev).dgpu
    assert not profiles.profile(ctx("Surface Laptop 3", cpu="amd").dev).iptsd
    assert profiles.profile(ctx("Surface Pro", sku="Surface_Pro_1796").dev).known
    assert not profiles.profile(ctx("Surface Pro", sku="something-else").dev).known
    assert profiles.profile(ctx("Surface Pro 7+").dev).name == "Surface Pro 7+"
    assert profiles.profile(ctx("Surface Pro 10 for Business").dev).known


def test_unlisted_models_get_only_the_base_set():
    dev = ctx("Surface Pro, 11th Edition").dev
    assert profiles.allowed("base-packages", dev) and not profiles.allowed("psr-off", dev)


def test_dry_run_changes_nothing(root):
    put(root, "/proc/cmdline", "quiet")
    before = sorted(p for p in root.rglob("*"))
    lines = actions.setup_preview(ctx(), None, [])
    assert lines[-1] == "Nothing was changed." and sorted(p for p in root.rglob("*")) == before


def test_log_keeps_lines(tmp_path, monkeypatch):
    monkeypatch.setenv("SC_LOG_DIR", str(tmp_path))
    actionlog.record("one")
    actionlog.record("two")
    assert [x.split(" ", 2)[2] for x in actionlog.path().read_text().splitlines()] == ["one", "two"]
