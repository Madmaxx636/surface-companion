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


# ------------------------------------------------------------------ raising the power limits (opt-in, capped)

@pytest.fixture
def low(hw):
    """A firmware that leaves the CPU at 15 W sustained and 25 W burst, like a Surface Book 2."""
    put(hw, f"{R}/constraint_0_power_limit_uw", "15000000")
    put(hw, f"{R}/constraint_1_power_limit_uw", "25000000")
    return hw


def test_max_performance_raises_the_power_limits_to_the_ceiling_and_keeps_the_temperature(low):
    throttle.configure("ac", {"preset": "max"})
    assert values() == (10, 28000000, 40000000, 0)               # temperature offset and turbo are the firmware's
    st = throttle.state()
    assert st["ceiling"] == {"pl1": 28, "pl2": 40} and st["values"]["ac"] == {"temp": 90, "pl1": 28, "pl2": 40, "turbo": True}


def test_a_firmware_that_already_allows_more_keeps_its_own_values(hw):
    throttle.configure("ac", {"preset": "max"})
    assert values() == (10, 28000000, 61000000, 0)               # 25 W is raised to the ceiling; 61 W is already above it


def test_custom_goes_above_the_firmware_only_when_raise_is_on_and_never_above_the_ceiling(low):
    throttle.configure("ac", {"preset": "custom", "temp": 105, "pl1": 90, "pl2": 200, "turbo": True})
    assert values() == (10, 15000000, 25000000, 0)               # raise is off: clamped to the firmware, as before
    throttle.configure("ac", {"preset": "custom", "temp": 105, "pl1": 90, "pl2": 200, "turbo": True, "raise": True})
    assert values() == (10, 28000000, 40000000, 0)               # raise is on: stops at the ceiling; temperature still capped
    throttle.configure("ac", {"preset": "custom", "pl1": 20, "pl2": 30, "turbo": True, "raise": True})
    assert values()[1:3] == (20000000, 30000000)


def test_the_other_presets_ignore_raise(low):
    throttle.configure("ac", {"preset": "balanced", "raise": True})
    assert values()[1] <= 15000000


def test_default_puts_the_firmware_values_back_and_a_restart_forgets_the_raise(low):
    throttle.configure("ac", {"preset": "max"})
    throttle.configure("ac", {"preset": "default"})
    assert values() == (10, 15000000, 25000000, 0)
    throttle.configure("ac", {"preset": "max"})
    put(low, f"{R}/constraint_0_power_limit_uw", "15000000")       # the firmware puts its value back
    throttle.apply()
    assert values()[1] == 28000000


def test_the_raise_applies_per_power_source(low, monkeypatch):
    throttle.configure("ac", {"preset": "max"})
    assert values()[1] == 28000000
    monkeypatch.setattr(throttle.automation, "on_ac", lambda: False)
    throttle.apply()                                              # on battery the setting is still Default
    assert values()[1:3] == (15000000, 25000000)


def test_a_limit_the_firmware_locks_is_reported_not_hidden(low, monkeypatch):
    real = sysfs.write

    def locked(path, value):
        if "constraint_0" in str(path):
            raise PermissionError(1, "Operation not permitted")
        real(path, value)
    monkeypatch.setattr(sysfs, "write", locked)
    with pytest.raises(RuntimeError, match="Some limits couldn't be changed"):
        throttle.configure("ac", {"preset": "max"})


# ------------------------------------------------------------------ boost time (the sustained limit's time window)

def with_window(hw, us="31981568"):
    put(hw, f"{R}/constraint_0_time_window_us", us)
    put(hw, f"{R}/constraint_1_time_window_us", "2440")


def window():
    return sysfs.read_int(f"{R}/constraint_0_time_window_us")


def test_a_machine_without_the_window_shows_no_boost_time(hw):
    assert "window" not in throttle.state()["factory"] and "window" not in throttle.state()["ceiling"]


def test_boost_time_is_read_only_the_long_term_window_and_shown_in_seconds(hw):
    with_window(hw)
    st = throttle.state()
    assert st["factory"]["window"] == 32 and st["ceiling"]["window"] == 56 and st["values"]["ac"]["window"] == 32
    assert throttle.apply() == [] and window() == 31981568               # nothing chosen: nothing written
    assert sysfs.read_int(f"{R}/constraint_1_time_window_us") == 2440      # the short burst window is never touched


def test_boost_time_can_be_shortened_but_only_lengthened_when_raising_is_allowed(hw):
    with_window(hw)
    throttle.configure("ac", {"preset": "custom", "window": 10})
    assert window() == 10_000_000
    throttle.configure("ac", {"preset": "custom", "window": 90})
    assert window() == 31981568                                           # not allowed above the firmware's without raise
    throttle.configure("ac", {"preset": "custom", "window": 90, "raise": True})
    assert window() == 56_000_000                                         # stops at the ceiling
    throttle.configure("ac", {"preset": "default"})
    assert window() == 31981568                                           # the firmware's exact value comes back


def test_max_performance_lengthens_the_boost_and_a_rounded_value_is_not_rewritten_forever(hw):
    with_window(hw)
    throttle.configure("ac", {"preset": "max"})
    assert window() == 56_000_000
    throttle.configure("ac", {"preset": "custom", "window": 32})
    put(hw, f"{R}/constraint_0_time_window_us", "31981568")               # the hardware rounded what we wrote
    writes = []
    orig = sysfs.write
    import surface_companion.hw.throttle as t
    t.sysfs.write = lambda p, v: (writes.append(str(p)), orig(p, v))[1]
    try:
        throttle.apply()
    finally:
        t.sysfs.write = orig
    assert not [w for w in writes if "time_window" in w]
