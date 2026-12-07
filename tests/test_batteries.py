"""Devices with more than one battery (Surface Book: screen and keyboard base)."""
import pytest

from conftest import put
from surface_companion import systemtest as st
from surface_companion.hw import battery
from surface_companion.pkg import distro as dist
from surface_companion import device


def bat(root, name, **v):
    d = root / f"sys/class/power_supply/{name}"
    d.mkdir(parents=True, exist_ok=True)
    base = {"type": "Battery", "capacity": "50", "status": "Discharging"}
    base.update({k: str(x) for k, x in v.items()})
    for k, x in base.items():
        (d / k).write_text(x + "\n")
    return d


def test_one_battery_reads_exactly_as_before(root):
    bat(root, "BAT1", capacity=80, status="Charging", energy_full=40000, energy_full_design=50000, cycle_count=120,
        charge_control_end_threshold=80)
    s = battery.state()
    assert (s["present"], s["name"], s["percent"], s["status"], s["health_percent"], s["cycles"], s["charge_limit"]) == \
        (True, "BAT1", 80, "Charging", 80, 120, 80)
    assert [b["name"] for b in s["batteries"]] == ["BAT1"] and not any(k.startswith("_") for k in s["batteries"][0])


def test_two_batteries_are_listed_and_combined_by_capacity(root):
    bat(root, "BAT1", capacity=100, status="Full", energy_full=20000, energy_full_design=30000, cycle_count=50)
    bat(root, "BAT2", capacity=40, status="Discharging", energy_full=60000, energy_full_design=60000, cycle_count=10)
    s = battery.state()
    assert [b["name"] for b in s["batteries"]] == ["BAT1", "BAT2"]
    assert s["percent"] == 55                                    # (100*20 + 40*60) / 80
    assert s["status"] == "Discharging" and s["health_percent"] == 89 and s["cycles"] is None   # 80000 / 90000
    assert s["name"] == "BAT1+BAT2"
    assert s["batteries"][0]["cycles"] == 50 and s["batteries"][1]["health_percent"] == 100


def test_combined_status_prefers_charging_then_discharging(root):
    bat(root, "BAT1", status="Full")
    bat(root, "BAT2", status="Charging")
    assert battery.state()["status"] == "Charging"
    bat(root, "BAT2", status="Full")
    assert battery.state()["status"] == "Full"
    bat(root, "BAT2", status="Not charging")
    assert battery.state()["status"] == "Full"                   # no charging or discharging battery: the first one's word


def test_missing_sizes_fall_back_to_a_plain_average_and_accessory_batteries_are_ignored(root):
    bat(root, "BAT1", capacity=90)
    bat(root, "BAT2", capacity=50)
    bat(root, "hid-mouse", capacity=10, scope="Device")
    s = battery.state()
    assert s["percent"] == 70 and len(s["batteries"]) == 2 and s["health_percent"] is None


def test_charge_limit_is_set_on_every_battery_that_supports_it(root):
    a = bat(root, "BAT1", charge_control_end_threshold=100)
    b = bat(root, "BAT2", charge_control_end_threshold=100)
    c = bat(root, "BAT3")                                       # no limit control
    battery.set_charge_limit(80)
    assert (a / "charge_control_end_threshold").read_text().strip() == "80"
    assert (b / "charge_control_end_threshold").read_text().strip() == "80"
    assert not (c / "charge_control_end_threshold").exists()
    battery.set_charge_limit(10)                                # clamped to 50
    assert (a / "charge_control_end_threshold").read_text().strip() == "50"
    (a / "charge_control_end_threshold").unlink()
    (b / "charge_control_end_threshold").unlink()
    with pytest.raises(RuntimeError, match="does not support"):
        battery.set_charge_limit(80)


def test_no_battery(root):
    assert battery.state() == {"present": False}


def test_system_test_reports_each_battery_and_judges_by_the_weakest(root):
    bat(root, "BAT1", capacity=90, energy_full=20000, energy_full_design=40000)          # 50% health
    bat(root, "BAT2", capacity=80, energy_full=60000, energy_full_design=60000)
    x = st.Ctx(device.Device(model="Surface Book 2", family="book"), dist.Distro(id="ubuntu", family="debian"))
    r = st.run_check("battery", x)
    assert r["status"] == "fail" and "BAT1 90% (health 50%)" in r["detail"] and "BAT2 80%" in r["detail"]


def test_overview_and_power_pages_list_each_battery(root, monkeypatch):
    from test_ui import _win, _base_state
    app, w, saved = _win(monkeypatch)
    for key in ("overview", "sleep"):
        w.pages[key]._app = app
    bats = [{"name": "BAT1", "percent": 90, "status": "Full", "health_percent": 80, "cycles": 12, "charge_limit": None},
            {"name": "BAT2", "percent": 40, "status": "Discharging", "health_percent": None, "cycles": None, "charge_limit": None}]
    st_ = _base_state(battery={"present": True, "name": "BAT1+BAT2", "percent": 62, "status": "Discharging",
                               "health_percent": 85, "cycles": None, "charge_limit": None, "batteries": bats})
    w.pages["overview"].update_state(st_)
    w.pages["sleep"].update_state(st_)
    for key in ("overview", "sleep"):
        text = w.pages[key].bat_text.text()
        assert "62% · Discharging" in text and "BAT1: 90% · Full · health 80% · 12 cycles" in text
        assert "BAT2: 40% · Discharging" in text
    single = _base_state()
    w.pages["overview"].update_state(single)
    assert "Batteries:" not in w.pages["overview"].bat_text.text()
    w.close()
