"""Surface Book 2 / Marvell 88W8897 support gaps. One section per item."""
import subprocess

import pytest

from conftest import put
from surface_companion import actions, device, sysfs, systemtest as st
from surface_companion.pkg import distro as dist, planner


def mkdev(model="Surface Book 2", family="book", sku="", has_dtx=False, **kw):
    return device.Device(vendor="Microsoft Corporation", model=model, family=family, sku=sku, is_surface=True,
                         has_dtx=has_dtx, **kw)


def ctx(dev=None):
    return st.Ctx(dev or mkdev(), dist.Distro(id="ubuntu", family="debian"))


def runner(monkeypatch, table):
    """Fake sysfs.run: `table` maps an argv prefix (tuple) to stdout, or to (returncode, stdout)."""
    def run(argv, timeout=10, **kw):
        for prefix, out in table.items():
            if tuple(argv[:len(prefix)]) == prefix:
                rc, text = out if isinstance(out, tuple) else (0, out)
                return subprocess.CompletedProcess(argv, rc, text, "")
        return subprocess.CompletedProcess(argv, 1, "", "")
    monkeypatch.setattr(sysfs, "run", run)


# ================================================================== 1. surface-dtx-daemon status and system test

def test_dtx_status_is_none_without_a_detachable_screen(root):
    assert planner.dtx_status(mkdev("Surface Laptop 3", "laptop")) is None


def test_dtx_installed_means_binary_or_unit_file(root, monkeypatch):
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    assert planner.dtx_installed() is False
    put(root, "/usr/lib/systemd/system/surface-dtx-daemon.service", "[Unit]\n")
    assert planner.dtx_installed() is True
    (root / "usr/lib/systemd/system/surface-dtx-daemon.service").unlink()
    monkeypatch.setattr(sysfs, "have", lambda c: c == "surface-dtx-daemon")
    assert planner.dtx_installed() is True


def test_dtx_status_reports_installed_and_running_state(root, monkeypatch):
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    assert planner.dtx_status(mkdev()) == {"installed": False}
    put(root, "/usr/lib/systemd/system/surface-dtx-daemon.service", "")
    monkeypatch.setattr(planner, "active_session_users", lambda: ["lane"])
    states = {"surface-dtx-daemon.service": "active", "surface-dtx-userd.service": "inactive"}
    monkeypatch.setattr(sysfs, "run", lambda argv, timeout=10, **kw: subprocess.CompletedProcess(argv, 0, states[argv[-1]] + "\n", ""))
    s = planner.dtx_status(mkdev())
    assert s["installed"] and not s["running"] and s["state"]["user"]["lane"]["surface-dtx-userd.service"] == "inactive"
    states["surface-dtx-userd.service"] = "active"
    assert planner.dtx_status(mkdev())["running"] is True
    assert planner.dtx_status(mkdev("Surface Laptop 3", "laptop", has_dtx=True))["installed"]    # /dev/surface/dtx counts too


def test_system_test_dtx_check_skips_warns_and_passes_as_specified(root, monkeypatch):
    laptop = ctx(mkdev("Surface Laptop 3", "laptop"))
    assert st.run_check("dtx", laptop)["status"] == "skip"
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    r = st.run_check("dtx", ctx())
    assert r["status"] == "skip" and "isn't installed" in r["detail"] and r["goto"] == "software"
    put(root, "/usr/lib/systemd/system/surface-dtx-daemon.service", "")
    runner(monkeypatch, {("systemctl", "is-active"): (3, "inactive\n")})
    r = st.run_check("dtx", ctx())
    assert r["status"] == "warn" and "not running" in r["detail"] and r["goto"] == "software"
    runner(monkeypatch, {("systemctl", "is-active"): "active\n"})
    assert st.run_check("dtx", ctx())["status"] == "ok"
    assert "dtx" in st.TITLES and "dtx" in st.check_ids()


def test_slow_state_carries_the_dtx_status_for_the_book_page(root, monkeypatch):
    monkeypatch.setattr(actions, "get_device", lambda: mkdev())
    actions._slow_cache.v = None
    monkeypatch.setattr(planner, "dtx_status", lambda dev: {"installed": False})
    assert actions.slow_state()["dtx"] == {"installed": False}
    actions._slow_cache.v = None


def test_book_page_shows_the_daemon_state_with_the_right_button(root, monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    page = w.pages["book"]
    page._got_slow({"dtx": None})
    assert page.dtx_card.isHidden()
    page._got_slow({"dtx": {"installed": False}})
    assert not page.dtx_card.isHidden() and page.dtx_pill.text() == "Not installed" and page.dtx_btn.text() == "Install"
    page._got_slow({"dtx": {"installed": True, "running": True, "state": {"system": {}, "user": {}}}})
    assert page.dtx_pill.text() == "Running" and page.dtx_btn.isHidden()
    page._got_slow({"dtx": {"installed": True, "running": False,
                            "state": {"system": {"surface-dtx-daemon.service": "active"},
                                      "user": {"lane": {"surface-dtx-userd.service": "inactive"}}}}})
    assert page.dtx_pill.text() == "Not running" and page.dtx_btn.text() == "Enable services"
    assert "surface-dtx-userd (lane): inactive" in page.dtx_row.desc.text()
    w.close()


# ================================================================== 2. dGPU in use before detach

import os  # noqa: E402

from surface_companion.hw import book  # noqa: E402


def dgpu_world(root, addr="0000:01:00.0", render="renderD129"):
    put(root, f"/sys/bus/pci/devices/{addr}/vendor", "0x10de")
    put(root, f"/sys/bus/pci/devices/{addr}/class", "0x030200")
    put(root, f"/sys/bus/pci/devices/{addr}/drm/{render}/dev", "226:129")
    put(root, "/sys/bus/pci/devices/0000:00:02.0/vendor", "0x8086")                  # the integrated GPU
    put(root, "/sys/bus/pci/devices/0000:00:02.0/class", "0x030000")
    put(root, "/sys/bus/pci/devices/0000:00:02.0/drm/renderD128/dev", "226:128")


def holds(root, pid, comm, *targets):
    put(root, f"/proc/{pid}/comm", comm)
    fd = root / f"proc/{pid}/fd"
    fd.mkdir(parents=True, exist_ok=True)
    for i, t in enumerate(targets):
        (fd / str(3 + i)).symlink_to(t)                    # a symlink's target text is all /proc exposes


@pytest.fixture(autouse=True)
def quick_recheck(monkeypatch):
    monkeypatch.setattr(book, "HOLD_RECHECK", 0)


def test_no_dgpu_means_no_users(root):
    holds(root, 10, "firefox", "/dev/nvidia0")
    assert book.dgpu_users() == []


def test_dgpu_users_finds_nvidia_nodes_and_the_dgpu_render_node_only(root):
    dgpu_world(root)
    holds(root, 101, "blender", "/dev/null", "/dev/nvidia0", "/dev/nvidiactl")        # two nodes: listed once
    holds(root, 102, "obs", "/dev/dri/renderD129")                                     # the dGPU's render node
    holds(root, 103, "kwin_wayland", "/dev/dri/renderD128", "/dev/dri/card1")          # the Intel GPU: not counted
    holds(root, 104, "bash", "/dev/pts/0")
    put(root, "/proc/self/comm", "self")                                               # not a pid directory
    put(root, "/proc/cpuinfo", "x")
    assert book.dgpu_users() == [{"pid": 101, "comm": "blender", "node": "/dev/nvidia0"},
                                 {"pid": 102, "comm": "obs", "node": "/dev/dri/renderD129"}]


def test_render_node_is_mapped_through_the_dgpu_pci_address_not_a_hardcoded_name(root):
    dgpu_world(root, addr="0000:02:00.0", render="renderD130")
    holds(root, 7, "game", "/dev/dri/renderD130")
    holds(root, 8, "other", "/dev/dri/renderD129")
    assert [u["pid"] for u in book.dgpu_users()] == [7]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every /proc/<pid>/fd")
def test_unreadable_processes_are_skipped_quietly(root):
    dgpu_world(root)
    holds(root, 201, "visible", "/dev/nvidia0")
    holds(root, 202, "hidden", "/dev/nvidia0")
    (root / "proc/202/fd").chmod(0)
    try:
        assert [u["pid"] for u in book.dgpu_users()] == [201]
    finally:
        (root / "proc/202/fd").chmod(0o755)


def test_a_process_that_exits_mid_scan_is_ignored(root, monkeypatch):
    dgpu_world(root)
    holds(root, 301, "gone", "/dev/nvidia0")
    real = os.readlink

    def flaky(path, *a, **k):
        if "/301/" in str(path):
            raise FileNotFoundError(path)
        return real(path, *a, **k)
    monkeypatch.setattr(book.os, "readlink", flaky)
    assert book.dgpu_users() == []


def detach_world(monkeypatch, tmp_path, mode="laptop"):
    calls = []
    node = tmp_path / "dtx"
    node.write_text("")
    monkeypatch.setattr(book, "state", lambda: {"dtx": True, "mode": mode})
    monkeypatch.setattr(book, "_open", lambda flags=os.O_RDWR: os.open(node, os.O_RDONLY))
    monkeypatch.setattr(book.fcntl, "ioctl", lambda fd, req, *a: calls.append(req))
    return calls


def test_detach_refuses_while_the_gpu_is_busy_and_lists_who(root, monkeypatch, tmp_path):
    dgpu_world(root)
    holds(root, 101, "blender", "/dev/nvidia0")
    holds(root, 102, "obs", "/dev/dri/renderD129")
    calls = detach_world(monkeypatch, tmp_path)
    with pytest.raises(RuntimeError) as e:
        book.detach()
    assert "blender (pid 101)" in str(e.value) and "obs (pid 102)" in str(e.value) and "until you restart" in str(e.value)
    assert calls == []                                                   # the latch was not touched


def test_detach_force_and_idle_gpu_both_release_the_latch(root, monkeypatch, tmp_path):
    dgpu_world(root)
    holds(root, 101, "blender", "/dev/nvidia0")
    calls = detach_world(monkeypatch, tmp_path)
    note = root / book.DETACH_ANYWAY.lstrip("/")
    book.detach(force=True)
    assert calls == [book.LATCH_REQUEST] and note.exists()              # the detach handler is told to let it through
    (root / "proc/101/fd/3").unlink()
    book.detach()
    assert calls == [book.LATCH_REQUEST, book.LATCH_REQUEST] and not note.exists()


def test_detach_keeps_refusing_when_already_detached(root, monkeypatch, tmp_path):
    detach_world(monkeypatch, tmp_path, mode="tablet")
    with pytest.raises(RuntimeError, match="already detached"):
        book.detach(force=True)


def test_dbus_actions_pass_force_and_expose_the_user_list(root, monkeypatch):
    seen = []
    monkeypatch.setattr(book, "detach", lambda force=False: seen.append(force))
    monkeypatch.setattr(book, "dgpu_users", lambda: [{"pid": 1, "comm": "x", "node": "/dev/nvidia0"}])
    a = actions.build(actions.Settings(path=root / "s.json"))
    a["detach_clipboard"].fn({})
    a["detach_clipboard"].fn({"force": True})
    assert seen == [False, True] and a["detach_clipboard"].polkit == actions.POLKIT_DETACH
    assert a["get_dgpu_users"].fn({})[0]["comm"] == "x" and a["get_dgpu_users"].polkit == actions.POLKIT_READ


def book_page(monkeypatch):
    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    page = w.pages["book"]
    calls = []
    page.act = lambda action, args=None, ok=None: calls.append((action, args))
    page._app = app                                  # keep the QApplication alive for the whole test
    return w, page, calls


def test_detach_button_asks_about_gpu_users_and_forces_only_after_detach_anyway(root, monkeypatch):
    from surface_companion.ui import pages
    w, page, calls = book_page(monkeypatch)
    asked = []
    monkeypatch.setattr(pages, "confirm", lambda parent, title, text, detail="", ok_text="Continue", danger=False:
                        asked.append((title, detail, ok_text, danger)) or True)
    users = [{"pid": 101, "comm": "blender", "node": "/dev/nvidia0"}]
    page._detach_checked(users)
    assert asked[-1][0] == "The NVIDIA GPU is in use" and "blender (pid 101)" in asked[-1][1]
    assert asked[-1][2] == "Detach anyway" and asked[-1][3] is True
    assert calls[-1] == ("detach_clipboard", {"force": True})
    page._detach_checked([])
    assert asked[-1][0] == "Detach the screen?" and calls[-1] == ("detach_clipboard", {"force": False})
    monkeypatch.setattr(pages, "confirm", lambda *a, **k: False)                 # Cancel: nothing is sent
    n = len(calls)
    page._detach_checked(users)
    page._detach_checked([])
    assert len(calls) == n
    w.close()


def test_confirm_dialogs_default_to_cancel(root, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox
    from surface_companion.ui import dialogs
    from test_ui import _app
    app = _app()                                     # must stay referenced or Qt aborts
    seen = {}

    def fake_exec(self):
        seen["default"] = self.defaultButton().text()
        seen["buttons"] = [b.text() for b in self.buttons()]
        return 0
    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    assert dialogs.confirm(None, "t", "x", "d", "Detach anyway", danger=True) is False
    assert seen["default"] == "Cancel" and seen["buttons"] == ["Detach anyway", "Cancel"]
    assert app is not None


# ================================================================== 3. Wi-Fi + Bluetooth advisory (Marvell)

from surface_companion import fixes as fixes_pkg  # noqa: E402
from surface_companion.fixes.base import Ctx  # noqa: E402
from surface_companion.hw import wireless  # noqa: E402


def fix_rows(model, family, monkeypatch, run_table=None, have=()):
    monkeypatch.setattr(sysfs, "have", lambda c: c in have)
    runner(monkeypatch, run_table or {})
    dev = mkdev(model, family)
    return {r["id"]: r for r in fixes_pkg.evaluate(Ctx(dev, dist.Distro(id="ubuntu", family="debian", version="26.04")))}


def radios(root, bt_soft="0", bt_hard="0", wlan=True):
    put(root, "/sys/class/rfkill/rfkill1/type", "wlan")
    put(root, "/sys/class/rfkill/rfkill1/soft", "0")
    put(root, "/sys/class/rfkill/rfkill1/hard", "0")
    put(root, "/sys/class/rfkill/rfkill2/type", "bluetooth")
    put(root, "/sys/class/rfkill/rfkill2/soft", bt_soft)
    put(root, "/sys/class/rfkill/rfkill2/hard", bt_hard)
    if wlan:
        put(root, "/sys/class/net/wlan0/wireless/status", "0")


def test_bluetooth_enabled_needs_a_radio_that_is_not_blocked(root):
    assert wireless.bluetooth_enabled() is False                       # no radio at all
    radios(root)
    assert wireless.bluetooth_enabled() is True
    for soft, hard in (("1", "0"), ("0", "1")):
        radios(root, bt_soft=soft, bt_hard=hard)
        assert wireless.bluetooth_enabled() is False, (soft, hard)
    radios(root)
    put(root, "/sys/class/rfkill/rfkill2/type", "wlan")                # the only non-wlan radio is gone
    assert wireless.bluetooth_enabled() is False


@pytest.mark.parametrize("link,mhz", [
    ("Connected to aa:bb:cc:dd:ee:ff (on wlan0)\n\tSSID: Home\n\tfreq: 2412\n\tsignal: -50 dBm\n", 2412.0),
    ("Connected to aa:bb (on wlan0)\n\tfreq: 5240.0\n", 5240.0),
    ("Connected to aa:bb (on wlan0)\n\tfreq: 5745\n", 5745.0),
    ("Not connected.\n", None),
])
def test_connected_frequency_is_read_from_iw_link(root, monkeypatch, link, mhz):
    radios(root)
    monkeypatch.setattr(sysfs, "have", lambda c: c == "iw")
    runner(monkeypatch, {("iw", "dev", "wlan0", "link"): link})
    assert wireless.connected_freq_mhz() == mhz


def test_connected_frequency_is_unknown_without_iw_or_an_interface(root, monkeypatch):
    radios(root)
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    assert wireless.connected_freq_mhz() is None
    monkeypatch.setattr(sysfs, "have", lambda c: c == "iw")
    runner(monkeypatch, {("iw", "dev", "wlan0", "link"): "Connected (on wlan0)\n\tfreq: 2412\n"})
    (root / "sys/class/net/wlan0/wireless/status").unlink()
    (root / "sys/class/net/wlan0/wireless").rmdir()
    assert wireless.connected_freq_mhz() is None


LINK_24 = {("iw", "dev", "wlan0", "link"): "Connected to aa:bb (on wlan0)\n\tfreq: 2437\n"}
LINK_5 = {("iw", "dev", "wlan0", "link"): "Connected to aa:bb (on wlan0)\n\tfreq: 5180\n"}


def test_advisory_is_shown_only_when_bluetooth_is_on_and_wifi_is_on_2_4_ghz(root, monkeypatch):
    radios(root)
    row = fix_rows("Surface Book 2", "book", monkeypatch, LINK_24, have=("iw",))["marvell-wifi-bluetooth"]
    assert row["level"] == "advisory" and row["applicable"] is False and row["status"] == "available"
    assert "Turn Bluetooth off" in row["steps"] and "5 GHz" in row["steps"]
    assert row["source"].endswith("/Surface-Book-2")
    assert "marvell-wifi-bluetooth" not in fix_rows("Surface Book 2", "book", monkeypatch, LINK_5, have=("iw",))     # 5 GHz
    assert "marvell-wifi-bluetooth" not in fix_rows("Surface Book 2", "book", monkeypatch, {}, have=("iw",))         # not connected
    assert "marvell-wifi-bluetooth" not in fix_rows("Surface Book 2", "book", monkeypatch, LINK_24, have=())         # no iw
    radios(root, bt_soft="1")
    assert "marvell-wifi-bluetooth" not in fix_rows("Surface Book 2", "book", monkeypatch, LINK_24, have=("iw",))    # BT off


def test_advisory_applies_only_to_marvell_models(root, monkeypatch):
    radios(root)
    for model, fam in (("Surface Book 2", "book"), ("Surface Pro 4", "pro"), ("Surface Laptop 2", "laptop"), ("Surface 3", "surface3")):
        assert "marvell-wifi-bluetooth" in fix_rows(model, fam, monkeypatch, LINK_24, have=("iw",)), model
    for model, fam in (("Surface Laptop 3", "laptop"), ("Surface Book 3", "book"), ("Surface Pro 8", "pro")):
        assert "marvell-wifi-bluetooth" not in fix_rows(model, fam, monkeypatch, LINK_24, have=("iw",)), model


# ================================================================== 4. paired BLE devices (Marvell)

from surface_companion.hw import bluetooth  # noqa: E402

CLASSIC_HEADSET = """Device AA:BB:CC:DD:EE:01 (public)
\tName: Headphones
\tClass: 0x00240404 (2360324)
\tIcon: audio-headset
\tPaired: yes
\tUUID: Audio Source              (0000110a-0000-1000-8000-00805f9b34fb)
\tUUID: Audio Sink                (0000110b-0000-1000-8000-00805f9b34fb)
\tUUID: Handsfree                 (0000111e-0000-1000-8000-00805f9b34fb)
\tUUID: PnP Information           (00001200-0000-1000-8000-00805f9b34fb)
"""
BLE_KEYBOARD = """Device AA:BB:CC:DD:EE:02 (random)
\tName: Travel Keyboard
\tAppearance: 0x03c1
\tIcon: input-keyboard
\tPaired: yes
\tUUID: Generic Access Profile    (00001800-0000-1000-8000-00805f9b34fb)
\tUUID: Human Interface Device    (00001812-0000-1000-8000-00805f9b34fb)
\tUUID: Battery Service           (0000180f-0000-1000-8000-00805f9b34fb)
"""
PEN_PUBLIC = """Device AA:BB:CC:DD:EE:03 (public)
\tName: Surface Pen
\tPaired: yes
\tUUID: Generic Attribute Profile (00001801-0000-1000-8000-00805f9b34fb)
\tUUID: Device Information        (0000180a-0000-1000-8000-00805f9b34fb)
\tUUID: Vendor specific           (a1b2c3d4-0000-1000-8000-00805f9b34fb)
"""
DUAL_MODE_PHONE = """Device AA:BB:CC:DD:EE:04 (random)
\tName: Phone
\tPaired: yes
\tUUID: Generic Access Profile    (00001800-0000-1000-8000-00805f9b34fb)
\tUUID: Audio Sink                (0000110b-0000-1000-8000-00805f9b34fb)
"""
VENDOR_ONLY_PUBLIC = """Device AA:BB:CC:DD:EE:05 (public)
\tName: Gadget
\tPaired: yes
\tUUID: Vendor specific           (a1b2c3d4-0000-1000-8000-00805f9b34fb)
"""


@pytest.mark.parametrize("info,expected", [
    (CLASSIC_HEADSET, False), (BLE_KEYBOARD, True), (PEN_PUBLIC, True), (DUAL_MODE_PHONE, False),
    (VENDOR_ONLY_PUBLIC, False),
    ("Device AA:BB:CC:DD:EE:06 (random)\n\tName: x\n\tPaired: yes\n", True),         # random address, nothing contradicts it
    ("Device AA:BB:CC:DD:EE:07 (public)\n\tName: x\n\tAddressType: random\n", True),  # the other spelling of the same fact
    ("", False),
])
def test_ble_heuristic_is_conservative(info, expected):
    assert bluetooth.is_le(info) is expected


def bt_run(monkeypatch, devices, infos, have=True, new_style=True):
    bluetooth.clear_cache()
    monkeypatch.setattr(sysfs, "have", lambda c: have and c == "bluetoothctl")

    def run(argv, timeout=10, **kw):
        if argv[:3] == ["bluetoothctl", "devices", "Paired"]:
            return subprocess.CompletedProcess(argv, 0 if new_style else 1, devices if new_style else "", "")
        if argv[:2] == ["bluetoothctl", "paired-devices"]:
            return subprocess.CompletedProcess(argv, 0, devices, "")
        if argv[:2] == ["bluetoothctl", "info"]:
            return subprocess.CompletedProcess(argv, 0, infos.get(argv[2], ""), "")
        return subprocess.CompletedProcess(argv, 1, "", "")
    monkeypatch.setattr(sysfs, "run", run)


DEVICES = ("Device AA:BB:CC:DD:EE:01 Headphones\nDevice AA:BB:CC:DD:EE:02 Travel Keyboard\n"
           "Device AA:BB:CC:DD:EE:03 Surface Pen\nDevice AA:BB:CC:DD:EE:04 Phone\n")
INFOS = {"AA:BB:CC:DD:EE:01": CLASSIC_HEADSET, "AA:BB:CC:DD:EE:02": BLE_KEYBOARD,
         "AA:BB:CC:DD:EE:03": PEN_PUBLIC, "AA:BB:CC:DD:EE:04": DUAL_MODE_PHONE}


def test_paired_le_devices_lists_only_the_le_ones_by_name(root, monkeypatch):
    bt_run(monkeypatch, DEVICES, INFOS)
    assert [d["name"] for d in bluetooth.paired_le_devices()] == ["Travel Keyboard", "Surface Pen"]


def test_older_bluez_falls_back_to_paired_devices(root, monkeypatch):
    bt_run(monkeypatch, DEVICES, INFOS, new_style=False)
    assert len(bluetooth.paired_le_devices()) == 2


def test_no_bluetoothctl_means_unknown_not_empty(root, monkeypatch):
    bt_run(monkeypatch, DEVICES, INFOS, have=False)
    assert bluetooth.paired_le_devices() is None


def test_ble_advisory_names_the_devices_and_only_shows_for_marvell_models_with_le_pairings(root, monkeypatch):
    bt_run(monkeypatch, DEVICES, INFOS)
    rows = {r["id"]: r for r in fixes_pkg.evaluate(Ctx(mkdev(), dist.Distro(id="ubuntu", family="debian")))}
    r = rows["marvell-ble-paired"]
    assert r["level"] == "advisory" and r["status"] == "available" and r["applicable"] is False
    assert "Travel Keyboard" in r["note"] and "Surface Pen" in r["note"] and "Headphones" not in r["note"]
    assert "unpair" in r["steps"] and "Surface Pen" in r["steps"] and r["source"].endswith("/Supported-Devices-and-Features")
    bt_run(monkeypatch, DEVICES, INFOS)
    assert "marvell-ble-paired" not in {r["id"]: r for r in fixes_pkg.evaluate(
        Ctx(mkdev("Surface Laptop 3", "laptop"), dist.Distro(id="ubuntu", family="debian")))}
    bt_run(monkeypatch, "Device AA:BB:CC:DD:EE:01 Headphones\n", {"AA:BB:CC:DD:EE:01": CLASSIC_HEADSET})
    assert "marvell-ble-paired" not in {r["id"] for r in fixes_pkg.evaluate(Ctx(mkdev(), dist.Distro(id="ubuntu", family="debian")))}
    bt_run(monkeypatch, DEVICES, INFOS, have=False)                    # bluetoothctl missing: skipped
    assert "marvell-ble-paired" not in {r["id"] for r in fixes_pkg.evaluate(Ctx(mkdev(), dist.Distro(id="ubuntu", family="debian")))}


# ================================================================== 5. WPA3 not supported (Marvell)

def nm_run(monkeypatch, listing, keymgmt, have=True):
    wireless.clear_sae_cache()
    monkeypatch.setattr(sysfs, "have", lambda c: have and c == "nmcli")
    asked = []

    def run(argv, timeout=10, **kw):
        if argv[:5] == ["nmcli", "-t", "-f", "NAME,TYPE", "con"]:
            return subprocess.CompletedProcess(argv, 0, listing, "")
        if argv[:4] == ["nmcli", "-g", "802-11-wireless-security.key-mgmt", "con"]:
            asked.append(argv[-1])
            return subprocess.CompletedProcess(argv, 0, keymgmt.get(argv[-1], ""), "")
        return subprocess.CompletedProcess(argv, 1, "", "")
    monkeypatch.setattr(sysfs, "run", run)
    return asked


LISTING = ("Home WiFi:802-11-wireless\nCafe\\: Guest:802-11-wireless\nOffice:wifi\nGuest 2G:802-11-wireless\n"
           "Wired connection 1:802-3-ethernet\nvpn:wireguard\nlo:loopback\nDup:802-11-wireless\n")
KEYMGMT = {"Home WiFi": "sae\n", "Cafe: Guest": "wpa-psk\n", "Office": "sae\n", "Guest 2G": "\n", "Dup": "wpa-psk\nsae\n"}


def test_sae_connections_reads_key_mgmt_for_wifi_connections_only(root, monkeypatch):
    asked = nm_run(monkeypatch, LISTING, KEYMGMT)
    assert wireless.sae_connections() == ["Home WiFi", "Office", "Dup"]
    assert sorted(asked) == sorted(["Home WiFi", "Cafe: Guest", "Office", "Guest 2G", "Dup"])       # wired/vpn never queried


def test_nmcli_terse_escaping_is_undone_in_names(root, monkeypatch):
    nm_run(monkeypatch, "Cafe\\: WPA3:802-11-wireless\nback\\\\slash:wifi\n", {"Cafe: WPA3": "sae\n", "back\\slash": "sae\n"})
    assert wireless.sae_connections() == ["Cafe: WPA3", "back\\slash"]


def test_no_networkmanager_means_no_wpa3_findings(root, monkeypatch):
    nm_run(monkeypatch, LISTING, KEYMGMT, have=False)
    assert wireless.sae_connections() == []


def test_wpa3_advisory_lists_the_networks_and_only_shows_for_marvell_models(root, monkeypatch):
    nm_run(monkeypatch, LISTING, KEYMGMT)
    rows = {r["id"]: r for r in fixes_pkg.evaluate(Ctx(mkdev(), dist.Distro(id="ubuntu", family="debian")))}
    r = rows["marvell-wpa3"]
    assert r["level"] == "advisory" and r["status"] == "available" and r["applicable"] is False
    assert "Home WiFi" in r["note"] and "Office" in r["note"] and "Guest 2G" not in r["note"]
    assert "WPA2" in r["steps"] and "transition mode" in r["steps"] and r["source"].endswith("/Surface-Book-2")
    nm_run(monkeypatch, LISTING, KEYMGMT)
    assert "marvell-wpa3" not in {r["id"] for r in fixes_pkg.evaluate(
        Ctx(mkdev("Surface Laptop 3", "laptop"), dist.Distro(id="ubuntu", family="debian")))}
    nm_run(monkeypatch, "Home:802-11-wireless\n", {"Home": "wpa-psk\n"})                       # no WPA3 saved: not shown
    assert "marvell-wpa3" not in {r["id"] for r in fixes_pkg.evaluate(Ctx(mkdev(), dist.Distro(id="ubuntu", family="debian")))}


# ================================================================== 6d. camera table: Surface Book sizes and IR

from surface_companion.hw import camera  # noqa: E402


@pytest.mark.parametrize("sku,size,status", [
    ("Surface_Book_1832", "13.5", "ok"),
    ("Surface_Book_1793", "15", "unconfirmed"),
    ("", None, "unconfirmed"),
    ("Surface_Book_9999", None, "unconfirmed"),
])
def test_surface_book_2_size_comes_from_the_sku_and_only_the_13_inch_is_confirmed(root, sku, size, status):
    s = camera.state("Surface Book 2", sku)
    assert (s["size_inch"], s["wiki_status"]) == (size, status)
    assert s["isp"] == "IPU3" and s["ir_supported"] is False
    assert (s["note"] == "") == (status == "ok")
    if status == "unconfirmed":
        assert "13" in s["note"] and "unconfirmed" in s["note"]
    if sku == "Surface_Book_1793":
        assert '15"' in s["note"]
    if sku == "":
        assert "couldn't be read" in s["note"]


def test_ir_camera_is_unsupported_on_every_surface_book_the_wiki_covers(root):
    for model, status in (("Surface Book", "ok"), ("Surface Book 3", "none")):
        s = camera.state(model, "")
        assert s["ir_supported"] is False and s["wiki_status"] == status and s["note"] == ""
    s = camera.state("Surface Book 3", "")
    assert s["isp"] == "IPU4"


def test_other_models_are_unchanged_by_the_book_rules(root):
    for model in ("Surface Pro 6", "Surface Laptop 3", "Surface Go 3", "Surface Pro 7+"):
        s = camera.state(model, "Surface_Book_1793")
        assert s["ir_supported"] is None and s["size_inch"] is None and s["note"] == ""
    assert camera.state("Surface Pro 6")["wiki_status"] == "ok"


def test_slow_state_passes_the_sku_to_the_camera_table(root, monkeypatch):
    dev = mkdev("Surface Book 2", sku="Surface_Book_1793")
    monkeypatch.setattr(actions, "get_device", lambda: dev)
    actions._slow_cache.v = None
    assert actions.slow_state()["camera"]["size_inch"] == "15"
    actions._slow_cache.v = None


def test_system_test_camera_check_explains_unconfirmed_instead_of_saying_unsupported(root, monkeypatch):
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    runner(monkeypatch, {})
    r = st.run_check("camera", ctx(mkdev("Surface Book 2", sku="Surface_Book_1793")))
    assert r["status"] == "skip" and "unconfirmed" in r["detail"] and "unsupported" not in r["detail"]
    r = st.run_check("camera", ctx(mkdev("Surface Book 3", sku="")))
    assert r["status"] == "skip" and "unsupported" in r["detail"]


def test_cameras_page_shows_the_ir_row_and_the_unconfirmed_pill(root, monkeypatch):
    from PyQt6.QtWidgets import QLabel
    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    page = w.pages["camera"]
    page._app = app

    def shown():             # only rows still in the layout (removed ones are deleted lazily by Qt)
        return [lb.text() for i in range(page.rows.count()) for lb in page.rows.itemAt(i).widget().findChildren(QLabel)]
    page._got({"camera": dict(camera.state("Surface Book 2", "Surface_Book_1793"))})
    labels = shown()
    assert "Wiki: unconfirmed" in labels and "Not supported" in labels
    assert any('15"' in t and "unconfirmed" in t for t in labels)
    assert any("IR camera" in t for t in labels)
    page._got({"camera": dict(camera.state("Surface Laptop 3", ""))})
    labels = shown()
    assert "Not supported" not in labels and not any("IR camera" in t for t in labels)
    w.close()


# ================================================================== 6a. video group

from surface_companion.fixes import catalog as fixcat  # noqa: E402
from surface_companion.fixes import base as fixbase  # noqa: E402


def groups(root, members="", gid="44", passwd=None):
    put(root, "/etc/group", f"root:x:0:\nvideo:x:{gid}:{members}\nusers:x:100:\n")
    put(root, "/etc/passwd", passwd or "root:x:0:0:root:/root:/bin/bash\nlane:x:1000:1000:Lane:/home/lane:/bin/bash\n"
                                       "sam:x:1001:1001:Sam:/home/sam:/bin/bash\n")


def test_video_group_status_checks_the_desktop_user_never_root(root):
    groups(root, members="lane")
    assert camera.video_group(["lane"]) == {"user": "lane", "users": ["lane"], "exists": True, "in_group": True}
    assert camera.video_group(["sam"])["in_group"] is False
    assert camera.video_group(["root"])["user"] is None and camera.video_group(["root", "lane"])["user"] == "lane"
    assert camera.video_group(["lane", "sam"])["user"] is None and camera.video_group(["lane", "sam"])["in_group"] is None
    assert camera.video_group([])["in_group"] is None and camera.video_group(None)["in_group"] is None


def test_primary_group_membership_counts(root):
    groups(root, members="", passwd="lane:x:1000:44:Lane:/home/lane:/bin/bash\n")
    assert camera.video_group(["lane"])["in_group"] is True


def test_no_video_group_at_all_is_reported(root):
    put(root, "/etc/group", "root:x:0:\n")
    s = camera.video_group(["lane"])
    assert s["exists"] is False and s["in_group"] is None and camera.video_group_exists() is False


def test_camera_state_carries_user_in_video_group(root):
    groups(root, members="lane")
    assert camera.state("Surface Book 2", "", ["lane"])["user_in_video_group"] is True
    assert camera.state("Surface Book 2", "", ["sam"])["user_in_video_group"] is False
    s = camera.state("Surface Book 2", "", ["lane", "sam"])
    assert s["user_in_video_group"] is None and s["desktop_user"] is None
    assert camera.state("Surface Book 2")["user_in_video_group"] is None


def test_slow_state_looks_up_the_logged_in_users_for_the_group_check(root, monkeypatch):
    groups(root, members="lane")
    monkeypatch.setattr(actions, "get_device", lambda: mkdev())
    monkeypatch.setattr(planner, "active_session_users", lambda: ["lane"])
    actions._slow_cache.v = None
    assert actions.slow_state()["camera"]["user_in_video_group"] is True
    actions._slow_cache.v = None


def video_fix(monkeypatch, users, nodes=True, root=None):
    monkeypatch.setattr(fixcat, "_desktop_users", lambda: users)
    if nodes and root is not None:
        put(root, "/sys/class/video4linux/video0/name", "cam")
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    runner(monkeypatch, {})
    return fixes_pkg.evaluate(Ctx(mkdev(), dist.Distro(id="ubuntu", family="debian")))


def test_video_group_fix_is_offered_with_cameras_and_a_video_group_only(root, monkeypatch):
    groups(root)
    rows = {r["id"]: r for r in video_fix(monkeypatch, ["lane"], root=root)}
    r = rows["video-group"]
    assert r["status"] == "available" and r["level"] == "optional" and r["source"].endswith("/Camera-Support")
    assert "lane" in r["note"] and "log out" in r["note"].lower() and r["applicable"] and r["revertable"]
    import shutil
    shutil.rmtree(root / "sys/class/video4linux")                                                      # no camera nodes now
    assert "video-group" not in {x["id"] for x in video_fix(monkeypatch, ["lane"], nodes=False)}
    put(root, "/sys/class/video4linux/video0/name", "cam")
    put(root, "/etc/group", "root:x:0:\n")
    assert "video-group" not in {x["id"] for x in video_fix(monkeypatch, ["lane"], root=root)}          # no video group


def test_video_group_fix_says_it_cannot_tell_which_user_with_zero_or_several_logins(root, monkeypatch):
    groups(root)
    for users in ([], ["lane", "sam"]):
        r = {x["id"]: x for x in video_fix(monkeypatch, users, root=root)}["video-group"]
        assert r["status"] == "available" and "Can't tell which user" in r["note"]
        with pytest.raises(RuntimeError, match="Can't tell which user"):
            fixcat._video_apply(Ctx(mkdev(), dist.Distro()), lambda l: None)


def test_video_group_apply_runs_usermod_records_who_it_added_and_revert_uses_gpasswd(root, monkeypatch):
    groups(root)
    calls = []
    monkeypatch.setattr(fixcat, "sh", lambda argv, log, timeout=300: calls.append(argv))
    monkeypatch.setattr(fixcat, "_desktop_users", lambda: ["lane"])
    c = Ctx(mkdev(), dist.Distro())
    fixcat._video_apply(c, lambda l: None)
    assert calls == [["usermod", "-aG", "video", "lane"]]
    assert fixbase.is_managed(fixcat.VIDEO_ADDED) and fixcat._video_added() == ["lane"]
    groups(root, members="lane")                                        # the group change has now happened
    assert fixcat._video_detect(c) == "applied"
    fixcat._video_revert(c, lambda l: None)
    assert calls[-1] == ["gpasswd", "-d", "lane", "video"] and not (root / "var/lib/surface-companion/video-group-added").exists()


def test_video_group_apply_is_a_no_op_when_already_a_member_and_undo_leaves_it_alone(root, monkeypatch):
    groups(root, members="lane")
    calls = []
    monkeypatch.setattr(fixcat, "sh", lambda argv, log, timeout=300: calls.append(argv))
    monkeypatch.setattr(fixcat, "_desktop_users", lambda: ["lane"])
    c = Ctx(mkdev(), dist.Distro())
    fixcat._video_apply(c, lambda l: None)
    assert calls == [] and fixcat._video_added() == []
    with pytest.raises(RuntimeError, match="left alone"):
        fixcat._video_revert(c, lambda l: None)
    assert calls == []                                                   # never removed someone this app did not add


def test_video_group_marker_keeps_other_added_users_when_one_is_undone(root, monkeypatch):
    groups(root)
    monkeypatch.setattr(fixcat, "sh", lambda argv, log, timeout=300: None)
    fixcat._desktop_users = lambda: ["lane"]
    monkeypatch.setattr(fixcat, "_desktop_users", lambda: ["lane"])
    fixcat._video_apply(Ctx(mkdev(), dist.Distro()), lambda l: None)
    monkeypatch.setattr(fixcat, "_desktop_users", lambda: ["sam"])
    fixcat._video_apply(Ctx(mkdev(), dist.Distro()), lambda l: None)
    assert fixcat._video_added() == ["lane", "sam"]
    groups(root, members="lane,sam")
    fixcat._video_revert(Ctx(mkdev(), dist.Distro()), lambda l: None)
    assert fixcat._video_added() == ["lane"]


# ================================================================== 6c. Firefox advisory

def ff_rows(monkeypatch, model="Surface Book 2", family="book", have=("cam",)):
    monkeypatch.setattr(sysfs, "have", lambda c: c in have)
    runner(monkeypatch, {})
    return {r["id"]: r for r in fixes_pkg.evaluate(Ctx(mkdev(model, family), dist.Distro(id="ubuntu", family="debian")))}


def test_firefox_advisory_text_and_conditions(root, monkeypatch):
    r = ff_rows(monkeypatch)["firefox-pipewire-camera"]
    assert r["level"] == "advisory" and r["status"] == "available" and r["applicable"] is False
    assert "media.webrtc.camera.allow-pipewire" in r["steps"] and "116" in r["steps"] and "PipeWire libcamera plugin" in r["steps"]
    assert r["source"].endswith("/Camera-Support")
    assert "isn't installed yet" in r["note"]                                         # plugin missing: say so
    put(root, "/usr/lib/x86_64-linux-gnu/spa-0.2/libcamera/libspa-libcamera.so", "")
    assert ff_rows(monkeypatch)["firefox-pipewire-camera"]["note"] == ""
    assert "firefox-pipewire-camera" not in ff_rows(monkeypatch, have=())              # libcamera not installed
    assert "firefox-pipewire-camera" not in ff_rows(monkeypatch, "Surface Laptop 3", "laptop")   # UVC camera: not needed
    assert "firefox-pipewire-camera" not in ff_rows(monkeypatch, "Surface Pro 8", "pro")         # IPU6, not IPU3
    assert "firefox-pipewire-camera" in ff_rows(monkeypatch, "Surface Pro 6", "pro")


# ================================================================== 6b. virtual camera (v4l2loopback + gstreamer)

import re as _re  # noqa: E402

from surface_companion.fixes import virtualcam  # noqa: E402

CAM_LIST = ("Available cameras:\n"
            "1: Internal front camera (\\_SB_.PCI0.I2C2.CAMF)\n"
            "2: Internal back camera (\\_SB_.PCI0.I2C4.CAMR)\n")
FRONT, BACK = "\\_SB_.PCI0.I2C2.CAMF", "\\_SB_.PCI0.I2C4.CAMR"


def systemd_unquote(word: str) -> str:
    """What systemd makes of one double-quoted ExecStart word: C-style escapes, then %% and $$ specifiers."""
    assert word.startswith('"') and word.endswith('"')
    out, i, body = [], 0, word[1:-1]
    while i < len(body):
        c = body[i]
        if c == "\\":
            out.append(body[i + 1])
            i += 2
        elif c in "%$" and body[i + 1:i + 2] == c:
            out.append(c)
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def gst_unescape(text: str) -> str:
    """gst_parse_launch: a backslash makes the next character literal."""
    return _re.sub(r"\\(.)", r"\1", text)


# ---------------------------------------------------------------- listing cameras

def test_libcamera_camera_list_is_parsed_into_ids_and_labels(root, monkeypatch):
    monkeypatch.setattr(sysfs, "have", lambda c: c == "cam")
    runner(monkeypatch, {("cam", "--list"): CAM_LIST})
    assert camera.libcamera_cameras() == [{"id": FRONT, "label": "Internal front camera"},
                                          {"id": BACK, "label": "Internal back camera"}]
    runner(monkeypatch, {("cam", "--list"): "Available cameras:\n1: Camera (front) (\\_SB_.PCI0.CAM0)\n"})
    assert camera.libcamera_cameras() == [{"id": "\\_SB_.PCI0.CAM0", "label": "Camera (front)"}]
    runner(monkeypatch, {("cam", "--list"): "Available cameras:\n"})
    assert camera.libcamera_cameras() == []
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    assert camera.libcamera_cameras() == []


# ---------------------------------------------------------------- quoting survives gstreamer and systemd

def test_the_camera_id_survives_both_layers_of_escaping():
    for cam_id in (FRONT, BACK, "plain-id", "it's \\odd", "100%$HOME"):
        argv = virtualcam.pipeline(cam_id)
        prop = argv[2]
        assert prop.startswith("camera-name='") and prop.endswith("'")
        assert gst_unescape(prop[len("camera-name='"):-1]) == cam_id
        unit = virtualcam.unit_text(cam_id)
        line = next(ln for ln in unit.splitlines() if ln.startswith("ExecStart="))
        words = _re.findall(r'"(?:[^"\\]|\\.)*"', line[len("ExecStart="):])
        got = [systemd_unquote(w) for w in words]
        assert got == argv, cam_id                                              # systemd hands gst-launch the same argv


def test_the_unit_runs_the_wiki_pipeline_on_video42_with_queue():
    argv = virtualcam.pipeline(FRONT)
    assert argv[1] == "libcamerasrc" and argv[3:] == [
        "!", "video/x-raw,width=1280,height=720,framerate=30/1,format=NV12", "!", "videoconvert", "!",
        "video/x-raw,format=YUY2", "!", "queue", "!", "v4l2sink", "device=/dev/video42"]
    assert "queue" not in virtualcam.pipeline(FRONT, queue=False)
    unit = virtualcam.unit_text(FRONT)
    assert unit.startswith("[Unit]") and "[Service]" in unit and "[Install]" not in unit        # toggled by hand, not at login


# ---------------------------------------------------------------- the fix

class World:
    """A fake system for the virtual camera fix: records shell steps, tracks the v4l2loopback module and Secure Boot."""
    def __init__(self, monkeypatch, root, cams=CAM_LIST, module=False, sb=False, users=("lane",), loadable=True):
        self.module, self.sb, self.cmds, self.runs, self.loadable = module, sb, [], [], loadable
        monkeypatch.setattr(sysfs, "have", lambda c: c in ("cam",))
        monkeypatch.setattr(planner, "active_session_users", lambda: list(users))
        monkeypatch.setattr(virtualcam.shutil, "which", lambda n: "/usr/bin/" + n)

        def run(argv, timeout=10, **kw):
            self.runs.append(list(argv))
            if argv[:2] == ["modinfo", "-F"]:
                return subprocess.CompletedProcess(argv, 0 if self.module else 1, "v4l2loopback\n" if self.module else "", "")
            if argv[0] == "mokutil":
                return subprocess.CompletedProcess(argv, 0, "SecureBoot enabled\n" if self.sb else "SecureBoot disabled\n", "")
            if argv[:2] == ["cam", "--list"]:
                return subprocess.CompletedProcess(argv, 0, cams, "")
            if argv[:2] == ["modprobe", "-r"]:
                return subprocess.CompletedProcess(argv, 0, "", "")
            if argv[:2] == ["modprobe", "v4l2loopback"]:
                return subprocess.CompletedProcess(argv, 0 if self.loadable else 1, "", "Key was rejected by service")
            if argv[:2] == ["dkms", "status"]:
                return subprocess.CompletedProcess(argv, 0, "v4l2loopback/0.15.0, 7.3.10-1-surface, x86_64: installed\n", "")
            return subprocess.CompletedProcess(argv, 0, "", "")
        monkeypatch.setattr(sysfs, "run", run)

        def sh(argv, log, timeout=300):
            self.cmds.append(list(argv))
            if argv[:2] in (["apt-get", "install"], ["pacman", "-S"]):
                self.module = True
        monkeypatch.setattr(virtualcam, "sh", sh)


def vctx(family="debian", options=None, model="Surface Book 2"):
    return Ctx(mkdev(model), dist.Distro(id="x", family=family), options or {})


def test_fix_is_offered_for_ipu3_models_with_libcamera_and_a_camera_and_lists_the_choices(root, monkeypatch):
    World(monkeypatch, root)
    rows = {r["id"]: r for r in fixes_pkg.evaluate(vctx())}
    r = rows["virtualcam"]
    assert r["level"] == "optional" and r["status"] == "available" and r["source"].endswith("/Camera-Support")
    assert [c["id"] for c in r["choices"]] == [FRONT, BACK]
    assert "Internal front camera" in r["choices"][0]["label"] and FRONT in r["choices"][0]["label"]
    assert "queue" in r["note"]
    World(monkeypatch, root, cams="Available cameras:\n")                                          # libcamera sees none
    assert "virtualcam" not in {r["id"] for r in fixes_pkg.evaluate(vctx())}
    World(monkeypatch, root)
    for model in ("Surface Laptop 3", "Surface Pro 8", "Surface Book 3"):                           # UVC, IPU6, IPU4
        assert "virtualcam" not in {r["id"] for r in fixes_pkg.evaluate(vctx(model=model))}, model
    monkeypatch.setattr(sysfs, "have", lambda c: False)                                            # no cam tool
    assert "virtualcam" not in {r["id"] for r in fixes_pkg.evaluate(vctx())}


def test_apply_writes_the_managed_files_loads_the_module_and_reloads_user_managers(root, monkeypatch):
    w = World(monkeypatch, root, module=True)
    virtualcam.apply(vctx(options={"choice": BACK}), lambda l: None)
    assert (root / "etc/modprobe.d/surface-companion-v4l2loopback.conf").read_text().endswith(
        'options v4l2loopback video_nr=42 card_label="virtualcam" exclusive_caps=1 max_buffers=4\n')
    assert (root / "etc/modules-load.d/surface-companion-v4l2loopback.conf").read_text().endswith("v4l2loopback\n")
    unit = (root / "etc/systemd/user/surface-companion-virtualcam.service").read_text()
    assert "Managed by Surface Companion" in unit and "CAMR" in unit and "CAMF" not in unit
    for p in (virtualcam.MODPROBE_CONF, virtualcam.MODLOAD_CONF, virtualcam.UNIT):
        assert fixbase.is_managed(p)
    assert w.cmds == [["modprobe", "v4l2loopback"]]
    assert ["systemctl", "--user", "--machine=lane@.host", "daemon-reload"] in w.runs
    assert virtualcam.detect(vctx()) == "applied"


def test_apply_installs_the_module_per_family_and_refuses_where_it_cannot(root, monkeypatch):
    w = World(monkeypatch, root)
    virtualcam.apply(vctx("debian", {"choice": FRONT}), lambda l: None)
    assert w.cmds[0] == ["apt-get", "install", "-y", "v4l2loopback-dkms"]
    virtualcam.revert(vctx(), lambda l: None)
    w = World(monkeypatch, root)
    virtualcam.apply(vctx("arch", {"choice": FRONT}), lambda l: None)
    assert w.cmds[0] == ["pacman", "-S", "--needed", "--noconfirm", "v4l2loopback-dkms"]
    virtualcam.revert(vctx(), lambda l: None)
    w = World(monkeypatch, root)
    with pytest.raises(RuntimeError, match="RPM Fusion"):
        virtualcam.apply(vctx("fedora", {"choice": FRONT}), lambda l: None)
    with pytest.raises(RuntimeError, match="no automatic install"):
        virtualcam.apply(vctx("suse", {"choice": FRONT}), lambda l: None)
    assert w.cmds == [] and not (root / "etc/systemd/user/surface-companion-virtualcam.service").exists()   # nothing written
    assert not (root / "etc/modprobe.d/surface-companion-v4l2loopback.conf").exists()


def test_fedora_with_the_module_already_installed_just_writes_the_configuration(root, monkeypatch):
    w = World(monkeypatch, root, module=True)
    virtualcam.apply(vctx("fedora", {"choice": FRONT}), lambda l: None)
    assert w.cmds == [["modprobe", "v4l2loopback"]] and virtualcam.detect(vctx()) == "applied"


def test_secure_boot_makes_a_key_and_waits_for_the_restart_when_none_is_enrolled(root, monkeypatch):
    from surface_companion.fixes import pl4
    from surface_companion.fixes.base import WaitingForUser
    w = World(monkeypatch, root, sb=True, loadable=False)
    made = []
    monkeypatch.setattr(pl4, "enrolled_key", lambda: None)
    monkeypatch.setattr(pl4, "prepare_signing_key", lambda ctx, log: made.append(1))
    with pytest.raises(WaitingForUser, match="restart"):
        virtualcam.apply(vctx(options={"choice": FRONT}), lambda l: None)
    assert made == [1] and w.cmds == [] and not (root / "etc/systemd/user").exists()
    assert "Secure Boot is on" in virtualcam.note(vctx())


def test_secure_boot_with_an_enrolled_key_installs_and_rebuilds_the_module_signed(root, monkeypatch):
    from surface_companion.fixes import pl4
    w = World(monkeypatch, root, sb=True, loadable=False)
    monkeypatch.setattr(pl4, "enrolled_key", lambda: ("/k.priv", "/k.der"))
    real_sh = virtualcam.sh

    def sh(argv, log, timeout=300):
        w.cmds.append(list(argv))
        if argv[:2] == ["apt-get", "install"]:
            w.module = True
        if argv[:2] == ["dkms", "install"]:
            w.loadable = True                                              # the rebuilt, signed module loads
    monkeypatch.setattr(virtualcam, "sh", sh)
    virtualcam.apply(vctx(options={"choice": FRONT}), lambda l: None)
    assert w.cmds[0] == ["apt-get", "install", "-y", "v4l2loopback-dkms"]
    assert ["dkms", "install", "-m", "v4l2loopback", "-v", "0.15.0", "--force"] in w.cmds
    assert virtualcam.detect(vctx()) == "applied"
    w2 = World(monkeypatch, root, module=True, sb=True, loadable=True)       # already loads: nothing to build
    virtualcam.revert(vctx(), lambda l: None)
    virtualcam.apply(vctx(options={"choice": FRONT}), lambda l: None)
    assert not any(c[0] == "dkms" for c in w2.cmds)


def test_the_camera_choice_is_required_and_validated_against_what_libcamera_listed(root, monkeypatch):
    World(monkeypatch, root, module=True)
    with pytest.raises(RuntimeError, match="Pick which camera"):
        virtualcam.apply(vctx(), lambda l: None)                                                   # two cameras, no choice
    with pytest.raises(RuntimeError, match="isn't one libcamera lists"):
        virtualcam.apply(vctx(options={"choice": "x'; rm -rf /; '"}), lambda l: None)
    assert not (root / "etc/systemd/user").exists()
    World(monkeypatch, root, module=True, cams="Available cameras:\n1: Only camera (\\_SB_.PCI0.CAM0)\n")
    virtualcam.apply(vctx(), lambda l: None)                                                       # one camera: no choice needed
    assert "PCI0.CAM0" in (root / "etc/systemd/user/surface-companion-virtualcam.service").read_text()


def test_apply_rolls_everything_back_when_loading_the_module_fails(root, monkeypatch):
    w = World(monkeypatch, root, module=True)

    def boom(argv, log, timeout=300):
        raise RuntimeError("modprobe failed (1)")
    monkeypatch.setattr(virtualcam, "sh", boom)
    with pytest.raises(RuntimeError, match="modprobe failed"):
        virtualcam.apply(vctx(options={"choice": FRONT}), lambda l: None)
    for rel in ("etc/modprobe.d/surface-companion-v4l2loopback.conf", "etc/modules-load.d/surface-companion-v4l2loopback.conf",
                "etc/systemd/user/surface-companion-virtualcam.service"):
        assert not (root / rel).exists(), rel
    assert w.module is True


def test_a_package_that_installs_but_does_not_build_for_this_kernel_is_reported(root, monkeypatch):
    w = World(monkeypatch, root)

    def sh(argv, log, timeout=300):
        w.cmds.append(argv)                                                                          # install "succeeds", no module
    monkeypatch.setattr(virtualcam, "sh", sh)
    with pytest.raises(RuntimeError, match="no module was built"):
        virtualcam.apply(vctx(options={"choice": FRONT}), lambda l: None)


def test_never_overwrites_files_you_made(root, monkeypatch):
    World(monkeypatch, root, module=True)
    put(root, "/etc/modprobe.d/surface-companion-v4l2loopback.conf", "options v4l2loopback video_nr=9\n")
    with pytest.raises(RuntimeError, match="not overwriting"):
        virtualcam.apply(vctx(options={"choice": FRONT}), lambda l: None)
    assert (root / "etc/modprobe.d/surface-companion-v4l2loopback.conf").read_text() == "options v4l2loopback video_nr=9\n"
    assert not (root / "etc/systemd/user/surface-companion-virtualcam.service").exists()


def test_revert_removes_everything_it_wrote_stops_the_unit_and_leaves_the_package(root, monkeypatch):
    w = World(monkeypatch, root, module=True)
    virtualcam.apply(vctx(options={"choice": FRONT}), lambda l: None)
    put(root, "/etc/modprobe.d/50-my-own.conf", "# mine\n")
    w.runs.clear()
    virtualcam.revert(vctx(), lambda l: None)
    for rel in ("etc/modprobe.d/surface-companion-v4l2loopback.conf", "etc/modules-load.d/surface-companion-v4l2loopback.conf",
                "etc/systemd/user/surface-companion-virtualcam.service"):
        assert not (root / rel).exists(), rel
    assert (root / "etc/modprobe.d/50-my-own.conf").exists()
    assert ["systemctl", "--user", "--machine=lane@.host", "stop", "surface-companion-virtualcam.service"] in w.runs
    assert ["modprobe", "-r", "v4l2loopback"] in w.runs
    assert not any(c[:2] in (["apt-get", "remove"], ["apt", "remove"], ["pacman", "-R"]) for c in w.runs + w.cmds)    # package stays


# ---------------------------------------------------------------- start / stop toggle

def test_status_and_toggle_run_the_unit_for_each_logged_in_user(root, monkeypatch):
    w = World(monkeypatch, root, module=True)
    assert virtualcam.status(["lane"]) == {"installed": False, "active": {}}
    with pytest.raises(RuntimeError, match="isn't set up"):
        virtualcam.set_running(True, ["lane"])
    virtualcam.apply(vctx(options={"choice": FRONT}), lambda l: None)
    runner_calls = []

    def run(argv, timeout=10, **kw):
        runner_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "active\n" if "is-active" in argv else "", "")
    monkeypatch.setattr(sysfs, "run", run)
    assert virtualcam.status(["lane"]) == {"installed": True, "active": {"lane": "active"}}
    virtualcam.set_running(True, ["lane", "sam"])
    virtualcam.set_running(False, ["lane"])
    assert ["systemctl", "--user", "--machine=sam@.host", "start", "surface-companion-virtualcam.service"] in runner_calls
    assert ["systemctl", "--user", "--machine=lane@.host", "stop", "surface-companion-virtualcam.service"] in runner_calls
    with pytest.raises(RuntimeError, match="Nobody is logged in"):
        virtualcam.set_running(True, [])
    monkeypatch.setattr(sysfs, "run", lambda argv, timeout=10, **kw: subprocess.CompletedProcess(argv, 1, "", "Failed to start"))
    with pytest.raises(RuntimeError, match="Failed to start"):
        virtualcam.set_running(True, ["lane"])


# ---------------------------------------------------------------- service actions and the generic options plumbing

def test_set_virtualcam_action_uses_the_control_permission_and_logged_in_users(root, monkeypatch):
    seen = []
    monkeypatch.setattr(virtualcam, "set_running", lambda on, users: seen.append((on, users)))
    monkeypatch.setattr(planner, "active_session_users", lambda: ["lane"])
    a = actions.build(actions.Settings(path=root / "s.json"))["set_virtualcam"]
    a.fn({"on": True})
    a.fn({"on": False})
    assert seen == [(True, ["lane"]), (False, ["lane"])] and a.polkit == actions.POLKIT_CONTROL and not a.job


def test_apply_fix_passes_options_to_the_fix_and_rejects_malformed_ones(root, monkeypatch):
    got = []
    real = fixes_pkg.get

    def get(fid):
        f = real(fid)
        if fid == "virtualcam":
            monkeypatch.setattr(f, "apply", lambda ctx, log: got.append(dict(ctx.options)))
            monkeypatch.setattr(f, "confirm", lambda ctx: True)      # the stand-in apply changes nothing
        return f
    monkeypatch.setattr(fixes_pkg, "get", get)
    World(monkeypatch, root)
    monkeypatch.setattr(actions, "get_device", lambda: mkdev())
    monkeypatch.setattr(actions, "get_distro", lambda: dist.Distro(id="ubuntu", family="debian"))
    a = actions.build(actions.Settings(path=root / "s.json"))["apply_fix"]
    a.fn({"id": "virtualcam", "options": {"choice": FRONT}}, lambda l: None)
    assert got == [{"choice": FRONT}]
    for bad in ({"choice": 5}, ["choice"], "x"):
        with pytest.raises(ValueError, match="Invalid options"):
            a.fn({"id": "virtualcam", "options": bad}, lambda l: None)
    assert len(got) == 1


def test_evaluate_gives_no_choices_once_applied_or_for_fixes_without_any(root, monkeypatch):
    World(monkeypatch, root, module=True)
    rows = {r["id"]: r for r in fixes_pkg.evaluate(vctx())}
    assert rows["firefox-pipewire-camera"]["choices"] == [] and rows["virtualcam"]["choices"]
    virtualcam.apply(vctx(options={"choice": FRONT}), lambda l: None)
    assert {r["id"]: r for r in fixes_pkg.evaluate(vctx())}["virtualcam"]["choices"] == []


# ---------------------------------------------------------------- UI

def test_fixes_page_lets_you_pick_the_camera_and_sends_the_choice(root, monkeypatch):
    from PyQt6.QtWidgets import QComboBox
    from surface_companion.ui import pages
    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    page = w.pages["fixes"]
    page._app = app
    jobs = []
    page.win.run_job = lambda title, action, args, done=None: jobs.append((title, action, args))
    monkeypatch.setattr(pages, "confirm", lambda *a, **k: True)
    w.set_advanced(True)
    fx = {"id": "virtualcam", "title": "Virtual camera", "summary": "s", "category": "Camera", "source": "u", "level": "optional",
          "status": "available", "scope": "system", "reboot": False, "revertable": True, "steps": "", "applicable": True,
          "note": "", "choices": [{"id": FRONT, "label": "Internal front camera (x)"}, {"id": BACK, "label": "Internal back camera (y)"}]}
    page.render([fx])
    box = page._choice_boxes["virtualcam"]
    assert isinstance(box, QComboBox) and box.count() == 2
    box.setCurrentIndex(1)
    page.apply(fx)
    assert jobs[-1] == ("Virtual camera", "apply_fix", {"id": "virtualcam", "options": {"choice": BACK}})
    page.render([dict(fx, id="plain", choices=[])])
    assert page._choice_boxes == {}
    page.apply(dict(fx, id="plain", choices=[]))
    assert jobs[-1][2] == {"id": "plain"}                                                          # no options key at all
    w.close()


def test_cameras_page_shows_the_virtual_camera_switch_only_when_installed(root, monkeypatch):
    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    page = w.pages["camera"]
    page._app = app
    base = {"camera": dict(camera.state("Surface Book 2", "Surface_Book_1832"))}
    page._got({**base, "virtualcam": {"installed": False, "active": {}}})
    assert page.vcam_card.isHidden()
    page._got({**base, "virtualcam": {"installed": True, "active": {"lane": "inactive"}}})
    assert not page.vcam_card.isHidden() and not page.vcam_on.isChecked() and page.vcam_row.isEnabled()
    page._got({**base, "virtualcam": {"installed": True, "active": {"lane": "active"}}})
    assert page.vcam_on.isChecked()
    page._got({**base, "virtualcam": {"installed": True, "active": {}}})
    assert not page.vcam_row.isEnabled() and "Nobody is logged in" in page.vcam_row.desc.text()
    w.close()


# ================================================================== 7. performance mode needs AC on a Surface Book

AC_NOTE = "Changing the dGPU performance mode only takes effect on AC power."


def test_fast_state_reports_whether_mains_is_connected(root, monkeypatch):
    put(root, "/sys/class/power_supply/ADP1/type", "Mains")
    put(root, "/sys/class/power_supply/ADP1/online", "0")
    assert actions.fast_state()["on_ac"] is False
    put(root, "/sys/class/power_supply/ADP1/online", "1")
    assert actions.fast_state()["on_ac"] is True


def test_performance_page_shows_the_ac_note_only_on_a_book_running_on_battery(root, monkeypatch):
    from test_ui import _win, _base_state
    app, w, saved = _win(monkeypatch)
    page = w.pages["performance"]
    page._app = app
    book = {"model": "Surface Book 2", "family": "book", "kernel": "k", "is_surface": True, "has_dtx": True,
            "surface_kernel": True, "cpu_vendor": "intel"}
    page.update_state(_base_state(device=book, on_ac=False))
    assert not page.ac_note.isHidden() and page.ac_note.text() == AC_NOTE
    page.update_state(_base_state(device=book, on_ac=True))
    assert page.ac_note.isHidden()
    page.update_state(_base_state(device=book, on_ac=None))
    assert page.ac_note.isHidden()
    page.update_state(_base_state(on_ac=False))                                                   # a Laptop 3: not relevant
    assert page.ac_note.isHidden()
    w.close()


# ================================================================== 8. more Surface Book 2 items from the wiki and tracker

def _ids(dev, distro):
    return {r["id"]: r for r in fixes_pkg.evaluate(Ctx(dev, distro))}


def test_hotplug_wiki_is_linked_from_the_dgpu_advisory(root, monkeypatch):
    runner(monkeypatch, {})
    row = _ids(mkdev(), dist.Distro(id="ubuntu", family="debian"))["book-detach-gpu"]
    assert "github.com/linux-surface/surface-hotplug/wiki" in row["steps"]


def test_fedora_atomic_warning_only_on_a_book2_with_an_image_based_fedora(root, monkeypatch):
    runner(monkeypatch, {})
    atomic = dist.Distro(id="bazzite", family="fedora", immutable=True)
    row = _ids(mkdev(), atomic)["book2-fedora-atomic"]
    assert row["level"] == "advisory" and "bazzite/issues/3456" in row["steps"]
    assert "book2-fedora-atomic" not in _ids(mkdev(), dist.Distro(id="fedora", family="fedora"))            # Workstation
    assert "book2-fedora-atomic" not in _ids(mkdev(), dist.Distro(id="ubuntu", family="debian", immutable=True))
    assert "book2-fedora-atomic" not in _ids(mkdev("Surface Laptop 3"), atomic)


def _pacman(monkeypatch, installed, in_repo=True):
    calls = []

    def run(argv, timeout=10, **kw):
        calls.append(list(argv))
        if argv[:2] == ["pacman", "-Q"]:
            return subprocess.CompletedProcess(argv, 0 if installed else 1, "", "")
        if argv[:2] == ["pacman", "-Si"]:
            return subprocess.CompletedProcess(argv, 0 if in_repo else 1, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(sysfs, "run", run)
    monkeypatch.setattr(sysfs, "have", lambda c: c == "pacman")
    return calls


def test_arch_marvell_firmware_fix_detects_installs_and_stays_quiet_elsewhere(root, monkeypatch):
    arch = dist.Distro(id="arch", family="arch")
    _pacman(monkeypatch, installed=False)
    row = _ids(mkdev(), arch)["marvell-firmware-arch"]
    assert row["level"] == "recommended" and row["status"] == "available" and row["reboot"]
    _pacman(monkeypatch, installed=True)
    assert _ids(mkdev(), arch)["marvell-firmware-arch"]["status"] == "applied"
    _pacman(monkeypatch, installed=False, in_repo=False)                                           # older Arch without the split package
    assert _ids(mkdev(), arch)["marvell-firmware-arch"]["status"] != "available"
    _pacman(monkeypatch, installed=False)
    assert "marvell-firmware-arch" not in _ids(mkdev(), dist.Distro(id="ubuntu", family="debian"))
    assert "marvell-firmware-arch" not in _ids(mkdev("Surface Laptop 3"), arch)                    # no Marvell card
    cmds = []
    monkeypatch.setattr(fixcat, "sh", lambda argv, log, timeout=300: cmds.append(argv))
    fixes_pkg.get("marvell-firmware-arch").apply(Ctx(mkdev(), arch), lambda l: None)
    assert cmds == [["pacman", "-S", "--needed", "--noconfirm", "linux-firmware-marvell"]]


def test_s2idle_only_advisory_follows_the_sleep_modes_on_a_book2(root, monkeypatch):
    runner(monkeypatch, {})
    deb = dist.Distro(id="ubuntu", family="debian")
    put(root, "/sys/power/mem_sleep", "[s2idle]")
    row = _ids(mkdev(), deb)["book2-s2idle-only"]
    assert row["level"] == "advisory" and "issues/1562" in row["source"]
    assert "noapic" in row["steps"] and "Hibernate" in row["steps"]
    put(root, "/sys/power/mem_sleep", "[s2idle] deep")
    assert "book2-s2idle-only" not in _ids(mkdev(), deb)
    put(root, "/sys/power/mem_sleep", "[s2idle]")
    assert "book2-s2idle-only" not in _ids(mkdev("Surface Laptop 3"), deb)
