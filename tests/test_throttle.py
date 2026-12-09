import pytest
from conftest import put

from surface_companion import sysfs
from surface_companion.hw import throttle

R = "/sys/class/powercap/intel-rapl:0"
TCC = "/sys/class/thermal/cooling_device1"


@pytest.fixture
def hw(root, tmp_path, monkeypatch):
    monkeypatch.setenv("SC_STATE_DIR", str(tmp_path / "state"))
    put(root, "/proc/sys/kernel/random/boot_id", "boot-a")
    put(root, f"{TCC}/type", "TCC Offset")
    put(root, f"{TCC}/cur_state", "10")
    put(root, f"{R}/name", "package-0")
    put(root, f"{R}/constraint_0_name", "long_term")
    put(root, f"{R}/constraint_0_power_limit_uw", "25000000")
    put(root, f"{R}/constraint_1_name", "short_term")
    put(root, f"{R}/constraint_1_power_limit_uw", "61000000")
    put(root, throttle.NO_TURBO, "0")
    monkeypatch.setattr(throttle.automation, "on_ac", lambda: True)
    return root


def values():
    return (sysfs.read_int(f"{TCC}/cur_state"), sysfs.read_int(f"{R}/constraint_0_power_limit_uw"),
            sysfs.read_int(f"{R}/constraint_1_power_limit_uw"), sysfs.read_int(throttle.NO_TURBO))


def test_untouched_until_chosen(hw):
    assert throttle.apply() == [] and values() == (10, 25000000, 61000000, 0)
    assert throttle.state()["factory"] == {"temp": 90, "pl1": 25, "pl2": 61, "turbo": True}


def test_preset_lowers_and_default_restores(hw):
    throttle.configure("ac", {"preset": "quiet"})
    assert values() == (28, 10000000, 18000000, 1)
    throttle.configure("ac", {"preset": "default"})
    assert values() == (10, 25000000, 61000000, 0)


def test_custom_can_never_exceed_the_factory(hw):
    throttle.configure("ac", {"preset": "custom", "temp": 105, "pl1": 90, "pl2": 200, "turbo": True})
    assert values() == (10, 25000000, 61000000, 0)
    throttle.configure("ac", {"preset": "custom", "temp": 10, "pl1": 1, "pl2": 1, "turbo": False})
    assert values() == (40, 5000000, 5000000, 1)


def test_each_power_source_has_its_own_and_overwritten_values_return(hw, monkeypatch):
    throttle.configure("battery", {"preset": "cool"})
    assert values() == (10, 25000000, 61000000, 0)          # plugged in is still Default
    monkeypatch.setattr(throttle.automation, "on_ac", lambda: False)
    throttle.apply()
    assert values()[:2] == (22, 15000000)
    put(hw, f"{R}/constraint_0_power_limit_uw", "25000000")      # thermald or the firmware puts it back
    throttle.apply()
    assert values()[1] == 15000000


def test_factory_is_recorded_again_after_a_restart(hw):
    throttle.configure("ac", {"preset": "cool"})
    put(hw, "/proc/sys/kernel/random/boot_id", "boot-b")
    put(hw, f"{R}/constraint_0_power_limit_uw", "20000000")
    put(hw, f"{TCC}/cur_state", "10")
    throttle.apply()
    assert throttle.load()["factory"]["files"][f"{R}/constraint_0_power_limit_uw"] == 20000000
    assert values()[1] == 12000000


def test_temperature_is_held_by_capping_speed(hw):
    put(hw, "/sys/class/hwmon/hwmon5/name", "coretemp")
    put(hw, "/sys/class/hwmon/hwmon5/temp1_crit", "100000")
    put(hw, "/sys/class/hwmon/hwmon5/temp1_input", "95000")
    put(hw, throttle.MAX_PERF, "100")
    throttle.hold_temperature()
    assert sysfs.read_int(throttle.MAX_PERF) == 100          # Default: left alone
    throttle.configure("ac", {"preset": "balanced"})           # holds 85 C
    throttle.hold_temperature()
    throttle.hold_temperature()
    assert sysfs.read_int(throttle.MAX_PERF) == 80
    put(hw, "/sys/class/hwmon/hwmon5/temp1_input", "70000")
    throttle.hold_temperature()
    assert sysfs.read_int(throttle.MAX_PERF) == 83
    throttle.configure("ac", {"preset": "default"})
    throttle.hold_temperature()
    assert sysfs.read_int(throttle.MAX_PERF) == 100


def test_unsupported_device(root, tmp_path, monkeypatch):
    monkeypatch.setenv("SC_STATE_DIR", str(tmp_path))
    assert throttle.state() == {"supported": False} and throttle.apply() == []
    with pytest.raises(RuntimeError):
        throttle.configure("ac", {"preset": "cool"})
