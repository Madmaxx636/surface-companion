"""Screen rotation sensors: detection, the iio-sensor-proxy component, the system test and the Touch & Pen page."""
import pytest

from conftest import put
from surface_companion import actions, device, sysfs, systemtest as st
from surface_companion.hw import sensors
from surface_companion.pkg import catalog, distro as dist, planner


def iio(root, n, name, files=()):
    d = root / f"sys/bus/iio/devices/iio:device{n}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "name").write_text(name + "\n")
    for f in files:
        (d / f).write_text("0")


def book2():
    return device.Device(vendor="Microsoft Corporation", model="Surface Book 2", family="book", cpu_vendor="intel",
                         is_surface=True)


def test_accelerometer_light_sensor_and_tablet_switch_are_found(root):
    iio(root, 0, "accel_3d", ["in_accel_x_raw"])
    iio(root, 1, "als", ["in_illuminance_raw"])
    iio(root, 2, "gyro_3d", ["in_anglvel_x_raw"])
    put(root, "/proc/bus/input/devices", 'I: Bus=0019\nN: Name="Microsoft Surface KIP Tablet Mode Switch"\nH: Handlers=event9\n')
    s = sensors.state()
    assert s["accelerometer"] == ["accel_3d"] and s["light"] == ["als"] and s["can_rotate"]
    assert s["tablet_switch"] == "Microsoft Surface KIP Tablet Mode Switch"


def test_a_device_without_sensors_reports_nothing(root):
    s = sensors.state()
    assert s == {"accelerometer": [], "light": [], "tablet_switch": None, "proxy_installed": False, "can_rotate": False}


def test_accelerometer_found_by_its_files_even_with_an_odd_name(root):
    iio(root, 0, "cros-ec-accel", ["in_accel_x_raw"])
    iio(root, 1, "something", [])
    assert sensors.accelerometers() == ["cros-ec-accel"]


def test_proxy_is_found_by_binary_or_unit(root, monkeypatch):
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    assert sensors.proxy_installed() is False
    put(root, "/usr/lib/systemd/system/iio-sensor-proxy.service", "")
    assert sensors.proxy_installed() is True
    (root / "usr/lib/systemd/system/iio-sensor-proxy.service").unlink()
    put(root, "/usr/libexec/iio-sensor-proxy", "")
    assert sensors.proxy_installed() is True


def test_component_is_offered_only_where_there_is_an_accelerometer(root):
    comp = catalog.by_id("sensors")
    d = dist.Distro(id="ubuntu", family="debian")
    ok, why = planner.applicable(comp, book2(), d)
    assert not ok and "no accelerometer" in why
    iio(root, 0, "accel_3d", ["in_accel_x_raw"])
    assert planner.applicable(comp, book2(), d) == (True, "")
    for fam in ("debian", "fedora", "arch", "suse"):
        assert comp.packages[fam] == ["iio-sensor-proxy"] and comp.check_pkg[fam] == "iio-sensor-proxy"


def ctx():
    return st.Ctx(book2(), dist.Distro(id="ubuntu", family="debian"))


def test_system_test_check(root, monkeypatch):
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    assert "sensors" in st.check_ids() and st.TITLES["sensors"] == "Screen rotation sensors"
    assert st.run_check("sensors", ctx())["status"] == "skip"
    iio(root, 0, "accel_3d", ["in_accel_x_raw"])
    r = st.run_check("sensors", ctx())
    assert r["status"] == "warn" and "iio-sensor-proxy isn't installed" in r["detail"]
    put(root, "/usr/libexec/iio-sensor-proxy", "")
    assert st.run_check("sensors", ctx())["status"] == "ok"


def test_slow_state_carries_the_sensors(root, monkeypatch):
    iio(root, 0, "accel_3d", ["in_accel_x_raw"])
    monkeypatch.setattr(actions, "get_device", lambda: book2())
    monkeypatch.setattr(planner, "active_session_users", lambda: [])
    actions._slow_cache.v = None
    assert actions.slow_state()["sensors"]["accelerometer"] == ["accel_3d"]


def test_touch_and_pen_page_shows_rotation_rows_and_the_install_button(root, monkeypatch):
    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    page = w.pages["pen"]
    page._app = app
    base = {"pen": {"touch_devices": ["IPTS Touch"], "pen_devices": [], "iptsd_installed": True, "iptsd_active": True,
                    "iptsd_units": ["iptsd@x"], "libwacom_surface": True}}
    page._got({**base, "sensors": {"accelerometer": ["accel_3d"], "light": ["als"], "tablet_switch": None,
                                   "proxy_installed": False, "can_rotate": True}})
    assert not page.install_rot.isHidden()
    page._got({**base, "sensors": {"accelerometer": ["accel_3d"], "light": [], "tablet_switch": "KIP Tablet Mode Switch",
                                   "proxy_installed": True, "can_rotate": True}})
    assert page.install_rot.isHidden()
    page._got({**base, "sensors": sensors.state()})
    assert page.install_rot.isHidden()
    page._got(base)                                                                            # an older service without sensors
    w.close()
