from conftest import put

from surface_companion import sysfs
from surface_companion.device import Device
from surface_companion.fixes import auto, baseset, catalog
from surface_companion.fixes.base import Ctx
from surface_companion.hw import perf
from surface_companion.pkg import distro as dist


def ctx(model="Surface Laptop 3", cpu="intel", sku=""):
    return Ctx(Device(vendor="Microsoft Corporation", model=model, sku=sku, cpu_vendor=cpu, is_surface=True),
               dist.Distro(id="ubuntu", family="debian"))


def quiet(line):
    pass


def test_power_profile_rule_covers_both_sources(root, monkeypatch):
    monkeypatch.setattr(sysfs, "run", lambda argv, **k: __import__("subprocess").CompletedProcess(argv, 0, "", ""))
    baseset.profiles_apply(ctx(), quiet)
    text = (root / baseset.PROFILE_RULE.lstrip("/")).read_text()
    assert 'ATTR{online}=="1"' in text and "set performance" in text and "set balanced" in text
    assert baseset.profiles_detect(ctx()) == "applied"


def test_blocked_driver_line_is_removed_and_restored(root, monkeypatch):
    monkeypatch.setattr(sysfs, "run", lambda argv, **k: __import__("subprocess").CompletedProcess(argv, 0, "", ""))
    f = put(root, "/etc/modprobe.d/x.conf", "blacklist other\nblacklist surface_platform_profile\n")
    assert baseset.blocked_detect(ctx()) == "available"
    baseset.blocked_apply(ctx(), quiet)
    assert f.read_text() == "blacklist other\n" and perf.blocked_by() is None
    baseset.blocked_revert(ctx(), quiet)
    assert perf.blocked_by() == "/etc/modprobe.d/x.conf"


def test_thermald_config_only_for_the_model_it_was_written_for():
    assert catalog._thermal_dir(ctx("Surface Laptop")) == "surface_laptop_1"
    for model in ("Surface Laptop 3", "Surface Book 2", "Surface Pro 9", "Surface Laptop 4"):
        assert catalog._thermal_dir(ctx(model)) is None, model
    assert catalog._thermal_dir(ctx("Surface Laptop 4", cpu="amd")) == "surface_laptop_4a"
    assert catalog._thermal_dir(ctx("Surface Pro", sku="Surface_Pro_1796")) == "surface_pro_5"


def test_a_new_install_changes_nothing_until_setup(tmp_path):
    path = tmp_path / "autofix.json"
    path.write_text('{"await_setup": true}')
    assert auto.run(ctx(), "system", path, quiet, evaluate=lambda c: [1 / 0]) == []
    auto.finish_setup(path)
    assert not auto.load(path)["await_setup"]


def test_thermal_fix_is_offered_and_undoable_where_it_should_be(root, monkeypatch):
    """Through the real fix list: an exception in its checks would only show as "unknown"."""
    from surface_companion import fixes
    monkeypatch.setattr(sysfs, "have", lambda c: c == "thermald")
    rows = {r["id"]: r for r in fixes.evaluate(ctx("Surface Pro 7"))}
    assert rows["thermald-config"]["status"] == "available"
    assert "thermald-config" not in {r["id"] for r in fixes.evaluate(ctx("Surface Laptop 3"))}
    put(root, catalog.THERMAL_MANIFEST, "thermal-conf.xml\n")           # applied earlier, wrongly
    row = {r["id"]: r for r in fixes.evaluate(ctx("Surface Laptop 3"))}["thermald-config"]
    assert row["status"] == "applied" and row["revertable"] and "different model" in row["note"]
