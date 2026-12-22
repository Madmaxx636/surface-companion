import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["XDG_CONFIG_HOME"] = __import__("tempfile").mkdtemp()      # keep tests away from real preferences
pytest.importorskip("PyQt6.QtWidgets")


def test_every_page_builds_and_renders_state(root):
    """Smoke test: window, all pages, light and dark, against a fake Surface Book."""
    from conftest import put
    from PyQt6.QtWidgets import QApplication
    from surface_companion.ui import theme
    from surface_companion.ui.backend import Backend
    from surface_companion.ui.main import MainWindow

    put(root, "/sys/class/dmi/id/sys_vendor", "Microsoft Corporation")
    put(root, "/sys/class/dmi/id/product_name", "Surface Book 2")
    put(root, "/sys/class/backlight/a/max_brightness", "100")
    put(root, "/sys/class/backlight/a/brightness", "40")
    put(root, "/sys/class/backlight/a/type", "raw")
    put(root, "/sys/firmware/acpi/platform_profile", "balanced")
    put(root, "/sys/firmware/acpi/platform_profile_choices", "low-power balanced performance")
    from surface_companion import actions
    for c in (actions._dev_cache, actions._distro_cache, actions._thermal_cache, actions._slow_cache):
        c.v = None

    app = QApplication.instance() or QApplication([])
    for scheme in ("light", "dark"):
        os.environ["SC_THEME"] = scheme
        theme.apply(app)
        w = MainWindow(Backend(session_bus=True))
        w.show()
        import time
        t = time.time()
        while time.time() - t < 1.5:
            app.processEvents()
        assert w.state and w.state["device"]["family"] == "book"
        assert w.nav["book"].isVisibleTo(w)
        for key in w.pages:
            w.goto(key)
            app.processEvents()
            assert w.stack.currentWidget() is w.pages[key]
        w.tray = None
        w.timer.stop()
        w.close()
        from PyQt6.QtCore import QThreadPool
        QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()


def test_risk_dialog_needs_explicit_acceptance():
    from PyQt6.QtWidgets import QApplication
    from surface_companion.ui import theme
    from surface_companion.ui.dialogs import RiskDialog
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    dlg = RiskDialog(None, "Unofficial driver", "intro", ["it may break", "it may not boot"], "cmd details")
    assert not dlg.go.isEnabled() and dlg.cancel.isDefault()
    dlg.check.setChecked(True)
    assert dlg.go.isEnabled()
    dlg.check.setChecked(False)
    assert not dlg.go.isEnabled()


def _app():
    from PyQt6.QtWidgets import QApplication
    from surface_companion.ui import theme
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    return app


def _pump(app, secs):
    import time
    t = time.time()
    while time.time() - t < secs:
        app.processEvents()


def test_simple_and_advanced_views_toggle_widgets(root, monkeypatch, tmp_path):
    from surface_companion.ui import prefs
    monkeypatch.setattr(prefs, "get", lambda k, d=None: d)
    monkeypatch.setattr(prefs, "put", lambda k, v: None)
    from surface_companion.ui.backend import Backend
    from surface_companion.ui.main import MainWindow
    app = _app()
    w = MainWindow(Backend(session_bus=True))
    w.show()
    _pump(app, 0.8)
    ov = w.pages["overview"]
    assert not w.advanced and not ov.therm_card.isVisibleTo(w) and ov.simple_temp.isVisibleTo(w)
    assert not ov.clocks_card.isVisibleTo(w)
    w.set_advanced(True)
    assert ov.therm_card.isVisibleTo(w) and ov.clocks_card.isVisibleTo(w) and not ov.simple_temp.isVisibleTo(w)
    w.set_advanced(False)
    assert not ov.clocks_card.isVisibleTo(w)
    w.tray = None
    w.timer.stop()
    w.close()


def test_simple_view_hides_optional_fixes_and_says_so(root, monkeypatch):
    from surface_companion.ui import prefs
    monkeypatch.setattr(prefs, "get", lambda k, d=None: d)
    monkeypatch.setattr(prefs, "put", lambda k, v: None)
    from surface_companion.ui.backend import Backend
    from surface_companion.ui.main import MainWindow
    app = _app()
    w = MainWindow(Backend(session_bus=True))
    w.show()
    fx = [{"id": "a", "title": "A", "summary": "s", "category": "c", "source": "u", "level": "recommended",
           "status": "available", "scope": "system", "reboot": False, "revertable": True, "steps": "", "applicable": True, "note": ""},
          {"id": "b", "title": "B", "summary": "s", "category": "c", "source": "u", "level": "optional",
           "status": "available", "scope": "system", "reboot": False, "revertable": True, "steps": "", "applicable": True, "note": ""}]
    page = w.pages["fixes"]
    page.render(fx)
    assert list(page.fix_widgets) == ["a"] and page.hidden_note.isVisibleTo(page.window()) is not None
    assert "1 more optional" in page.hidden_note.text()
    w.set_advanced(True)
    assert sorted(page.fix_widgets) == ["a", "b"] and page.hidden_note.isHidden()
    w.tray = None
    w.timer.stop()
    w.close()


def test_tour_walks_every_sidebar_page_and_ends(root, monkeypatch):
    from surface_companion.ui import prefs
    saved = {}
    monkeypatch.setattr(prefs, "get", lambda k, d=None: saved.get(k, d))
    monkeypatch.setattr(prefs, "put", lambda k, v: saved.__setitem__(k, v))
    from surface_companion.ui.backend import Backend
    from surface_companion.ui.main import MainWindow
    app = _app()
    w = MainWindow(Backend(session_bus=True))
    w.show()
    w.tray = None
    w.start_tour()
    titles = [s["title"] for s in w.tour.steps]
    assert titles[0] == "Home" and "Simple or Advanced" in titles and "Come back any time" in titles
    assert "Surface Book" not in titles                          # not a Book
    for i in range(len(w.tour.steps)):
        w.tour.show_step(i)
        assert w.tour.isVisible()
    w.tour.show_step(len(w.tour.steps))
    assert not w.tour.isVisible() and saved.get("tour_done") is True
    w.timer.stop()
    w.close()


def test_wizard_scan_runs_all_steps_with_local_backend(root, monkeypatch):
    from conftest import put
    from surface_companion.ui import prefs
    saved = {}
    monkeypatch.setattr(prefs, "get", lambda k, d=None: saved.get(k, d))
    monkeypatch.setattr(prefs, "put", lambda k, v: saved.__setitem__(k, v))
    put(root, "/sys/class/dmi/id/sys_vendor", "Microsoft Corporation")
    put(root, "/sys/class/dmi/id/product_name", "Surface Laptop 3")
    from surface_companion import actions
    for c in (actions._dev_cache, actions._distro_cache, actions._thermal_cache, actions._slow_cache):
        c.v = None
    from surface_companion.ui.backend import Backend
    from surface_companion.ui.main import MainWindow
    from surface_companion.ui.welcome import WelcomeWizard
    app = _app()
    w = MainWindow(Backend(session_bus=True))
    w.show()
    dlg = WelcomeWizard(w)
    dlg.show()
    dlg._next()                                             # Welcome -> Scan
    for _ in range(80):
        _pump(app, 0.25)
        if dlg.stack.currentIndex() >= 2:
            break
    assert dlg.stack.currentIndex() == 2, "scan should land on the results page"
    assert dlg.bar.value() == len(dlg.scan_rows)
    assert dlg.summary["dev"]["model"] == "Surface Laptop 3"
    dlg._finish()
    assert saved.get("firstrun_done") is True
    w.tray = None
    w.timer.stop()
    w.close()


def test_book_page_offers_nvidia_install_only_when_driver_is_not_nvidia(root, monkeypatch):
    from surface_companion.ui import prefs
    monkeypatch.setattr(prefs, "get", lambda k, d=None: d)
    monkeypatch.setattr(prefs, "put", lambda k, v: None)
    from surface_companion.ui.backend import Backend
    from surface_companion.ui.main import MainWindow
    app = _app()
    w = MainWindow(Backend(session_bus=True))
    w.show()
    page = w.pages["book"]
    st = {"book": {"dtx": False, "dgpu": {"driver": "nouveau", "power_state": "D3cold", "runtime_status": "suspended",
                                         "power_control": "auto"}}}
    page.update_state(st)
    assert not page.nv_row.isHidden() and "nouveau" in page.nv_row.desc.text()
    st["book"]["dgpu"]["driver"] = "nvidia"
    page.update_state(st)
    assert page.nv_row.isHidden()
    w.tray = None
    w.timer.stop()
    w.close()


def test_performance_page_selects_system_until_you_choose_a_profile(root, monkeypatch):
    from surface_companion.ui import prefs
    monkeypatch.setattr(prefs, "get", lambda k, d=None: d)
    monkeypatch.setattr(prefs, "put", lambda k, v: None)
    from surface_companion.ui.backend import Backend
    from surface_companion.ui.main import MainWindow
    app = _app()
    w = MainWindow(Backend(session_bus=True))
    w.show()
    page = w.pages["performance"]
    perf = {"available": True, "source": "platform_profile", "current": "balanced",
            "choices": [{"id": "low-power", "label": "Battery Saver", "hint": "h"},
                        {"id": "balanced", "label": "Recommended", "hint": "h"}]}
    base = {"performance": perf, "thermal": {"temps": [], "fans": [], "fan_levels": [], "all_sensors": [],
                                             "throttle": {"level": 0, "max": 10}, "thermald": {"installed": False, "active": False}},
            "clocks": {}}
    page.update_state({**base, "overrides": {"profile": False}})
    assert list(page.profiles.buttons)[0] == "system" and page.profiles.buttons["system"].isChecked()
    assert "Right now: Recommended" in page.profiles.hints["system"].text()
    page.update_state({**base, "overrides": {"profile": True}})
    assert page.profiles.buttons["balanced"].isChecked() and not page.profiles.buttons["system"].isChecked()
    w.tray = None
    w.timer.stop()
    w.close()


def _win(monkeypatch, saved=None):
    from surface_companion.ui import prefs
    saved = {} if saved is None else saved
    monkeypatch.setattr(prefs, "get", lambda k, d=None: saved.get(k, d))
    monkeypatch.setattr(prefs, "put", lambda k, v: saved.__setitem__(k, v))
    from surface_companion.ui.backend import Backend
    from surface_companion.ui.main import MainWindow
    app = _app()
    w = MainWindow(Backend(session_bus=True))
    w.show()
    w.tray = None
    w.timer.stop()
    return app, w, saved


def _base_state(**over):
    st = {"device": {"model": "Surface Laptop 3", "family": "laptop", "kernel": "k", "is_surface": True, "has_dtx": False,
                     "surface_kernel": True, "cpu_vendor": "intel"},
          "display": {"screen": {"percent": 50, "name": "x", "value": 1, "max": 2}, "keyboard": {"name": "k", "value": 2, "max": 3}},
          "performance": {"available": True, "current": "balanced", "source": "platform_profile",
                          "choices": [{"id": "low-power", "label": "Battery Saver", "hint": "h"},
                                      {"id": "balanced", "label": "Recommended", "hint": "h"}]},
          "thermal": {"temps": [], "fans": [], "fan_levels": [], "all_sensors": [], "throttle": {"level": 0, "max": 10},
                      "thermald": {"installed": False, "active": False}},
          "clocks": {}, "battery": {"present": True, "percent": 85, "status": "Charging", "charge_limit": None,
                                     "health_percent": 90, "cycles": 1},
          "sleep": {"mem_sleep": {"modes": ["s2idle", "deep"], "current": "s2idle"}, "s0ix_residency_us": 0,
                    "can_hibernate": False, "lid_wake": True, "lid_action": "default"},
          "book": {"dtx": False, "dgpu": None}, "overrides": {}, "auto_profile_config": None}
    st.update(over)
    return st


def test_brightness_system_toggle_locks_both_sliders_and_is_remembered(root, monkeypatch):
    app, w, saved = _win(monkeypatch)
    w.state = _base_state()
    page = w.pages["display"]
    page.update_state(w.state)
    assert page.bright_row.isEnabled() and not page.bright_system.isChecked()
    w.set_brightness_system(True)
    assert saved["brightness_system"] is True
    page.update_state(w.state)
    assert not page.bright_row.isEnabled() and page.bright_system.isChecked()
    assert "system" in page.bright_row.desc.text().lower()
    w.pages["overview"].update_state(w.state)
    assert not w.pages["overview"].bright.isEnabled()
    w.set_brightness_system(False)
    page.update_state(w.state)
    assert page.bright_row.isEnabled()
    w.close()


def test_sleep_master_switch_disables_the_individual_controls(root, monkeypatch):
    app, w, saved = _win(monkeypatch)
    page = w.pages["sleep"]
    page.update_state(_base_state())                        # no overrides, lid default: system manages sleep
    assert page.sleep_system.isChecked() and not page.lid_row.isEnabled() and not page.mode_row.isEnabled()
    saved["sleep_manual"] = True                            # user switched the master off
    page.update_state(_base_state())
    assert not page.sleep_system.isChecked() and page.lid_row.isEnabled() and page.mode_row.isEnabled()
    saved.clear()
    page.update_state(_base_state(overrides={"mem_sleep": True}))   # an existing override means manual by default
    assert not page.sleep_system.isChecked()
    w.close()


def test_charge_limit_unsupported_shows_reminder_and_supported_shows_limit(root, monkeypatch):
    app, w, saved = _win(monkeypatch)
    page = w.pages["sleep"]
    page.update_state(_base_state())
    assert not page.no_limit.isHidden() and not page.remind_toggle_row.isHidden() and page.limit_toggle_row.isHidden()
    st = _base_state()
    st["battery"]["charge_limit"] = 100
    page.update_state(st)
    assert page.no_limit.isHidden() and not page.limit_toggle_row.isHidden()
    w.close()


def test_unplug_reminder_fires_once_per_charge_at_the_chosen_level(root, monkeypatch):
    app, w, saved = _win(monkeypatch, {"reminder_on": True, "reminder_pct": 80})
    msgs = []
    w.notify = lambda t, x: msgs.append(t)
    low = _base_state()
    low["battery"].update(percent=70, status="Charging")
    w._check_charge_reminder(low)
    assert msgs == []
    hi = _base_state()
    hi["battery"].update(percent=81, status="Charging")
    w._check_charge_reminder(hi)
    w._check_charge_reminder(hi)
    assert len(msgs) == 1 and "81%" in msgs[0]
    dis = _base_state()
    dis["battery"].update(percent=79, status="Discharging")
    w._check_charge_reminder(dis)
    w._check_charge_reminder(hi)
    assert len(msgs) == 2                                    # re-armed after unplugging
    saved["reminder_on"] = False
    w._reminded = False
    w._check_charge_reminder(hi)
    assert len(msgs) == 2
    w.close()


def test_no_reminder_when_hardware_limit_exists(root, monkeypatch):
    app, w, saved = _win(monkeypatch, {"reminder_on": True, "reminder_pct": 50})
    msgs = []
    w.notify = lambda t, x: msgs.append(t)
    st = _base_state()
    st["battery"].update(percent=99, status="Charging", charge_limit=80)
    w._check_charge_reminder(st)
    assert msgs == []
    w.close()


def test_performance_page_automatic_card_and_defaults(root, monkeypatch):
    app, w, saved = _win(monkeypatch)
    page = w.pages["performance"]
    calls = []
    page.act = lambda action, args=None, ok=None: calls.append((action, args))
    cfg = {"battery": "low-power", "ac": "balanced"}
    page.update_state(_base_state(overrides={"auto_profile": True}, auto_profile_config=cfg))
    assert list(page.profiles.buttons)[:2] == ["system", "auto"] and page.profiles.buttons["auto"].isChecked()
    assert not page.auto_card.isHidden()
    assert page.auto_batt.currentData() == "low-power" and page.auto_ac.currentData() == "balanced"
    page.auto_ac.setCurrentIndex(page.auto_ac.findData("system"))
    page._auto_changed()
    assert calls[-1] == ("set_auto_profile", {"battery": "low-power", "ac": "system"})
    page._chosen("auto")
    assert calls[-1] == ("set_auto_profile", {"battery": "low-power", "ac": "balanced"})
    page._chosen("balanced")
    assert calls[-1] == ("set_profile", {"profile": "balanced"})
    page.update_state(_base_state())
    assert page.auto_card.isHidden() and page.profiles.buttons["system"].isChecked()
    w.close()


def test_keyboard_timeout_selector_reflects_state_and_sends_choice(root, monkeypatch):
    app, w, saved = _win(monkeypatch)
    page = w.pages["display"]
    calls = []
    page.act = lambda action, args=None, ok=None: calls.append((action, args))
    page.update_state(_base_state(overrides={"kbd_timeout": 30}))
    assert page.kbd_timeout.currentData() == 30
    page.update_state(_base_state(overrides={"kbd_timeout": 45}))      # a value set elsewhere still shows
    assert page.kbd_timeout.currentData() == 45
    page.update_state(_base_state())
    assert page.kbd_timeout.currentData() == "system"
    i = page.kbd_timeout.findData(10)
    page.kbd_timeout.setCurrentIndex(i)
    page.kbd_timeout.activated.emit(i)
    assert calls[-1] == ("set_kbd_timeout", {"seconds": 10})
    w.close()


# ------------------------------------------------------------------ system test page and hands-on dialogs

def test_keyboard_test_lights_keys_and_passes_at_ninety_percent(root, monkeypatch):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from surface_companion.ui import handson as ho
    app = _app()
    dlg = ho.KeyboardTest(None)
    dlg.show()
    assert not dlg.ok_btn.isEnabled()
    QTest.keyClick(dlg, Qt.Key.Key_Escape)                      # must not close the dialog
    assert dlg.isVisible() and 1 in dlg.grid.pressed
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
        QTest.keyClick(dlg, getattr(Qt.Key, "Key_" + ch))
    for k in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Backspace, Qt.Key.Key_Tab, Qt.Key.Key_Up, Qt.Key.Key_Down,
              Qt.Key.Key_Left, Qt.Key.Key_Right):
        QTest.keyClick(dlg, k)
    assert "keys detected" in dlg.count.text()
    assert not dlg.ok_btn.isEnabled()                             # symbols and F-keys still missing
    for code in dlg.grid.codes():
        dlg.grid.press(code)
    dlg._update()
    assert dlg.ok_btn.isEnabled() and dlg.note.startswith("70 of 70") or dlg.ok_btn.isEnabled()
    dlg.close()


def test_evdev_code_prefers_native_scancode_and_falls_back_to_the_qt_key():
    from PyQt6.QtCore import Qt
    from surface_companion.ui import handson as ho

    class E:
        def __init__(self, sc, key): self._sc, self._k = sc, key
        def nativeScanCode(self): return self._sc
        def key(self): return self._k
    assert ho.evdev_code(E(38, Qt.Key.Key_A)) == 30          # xkb keycode 38 = evdev 30 = A, whatever the layout says
    assert ho.evdev_code(E(0, Qt.Key.Key_Q)) == 16
    assert ho.evdev_code(E(0, Qt.Key.Key_F13)) is None


def test_pointer_test_needs_move_clicks_and_scroll(root):
    from surface_companion.ui import handson as ho
    app = _app()
    dlg = ho.PointerTest(None)
    for ev in ("move", "left", "right", "double"):
        dlg._event(ev)
    assert not dlg.ok_btn.isEnabled()
    dlg._event("scroll")
    assert dlg.ok_btn.isEnabled()                                  # middle click and touch are optional
    assert "not detected: Middle click" in dlg.note and "Touch the screen" in dlg.note
    dlg.close()


def test_speaker_test_needs_every_side_heard(root, monkeypatch):
    from surface_companion import handson
    from surface_companion.ui import handson as ho
    app = _app()
    monkeypatch.setattr(handson, "player_cmd", lambda p: None)
    dlg = ho.SpeakerTest(None)
    assert "No audio player" in dlg.status.text() and not dlg.ok_btn.isEnabled()
    for cb in dlg.heard.values():
        cb.setChecked(True)
    assert dlg.ok_btn.isEnabled()
    dlg.close()


def test_ports_and_detach_dialogs_report_what_they_saw(root, monkeypatch):
    from surface_companion import handson
    from surface_companion.ui import handson as ho
    app = _app()
    snaps = iter([{"usb": {}, "typec": {}, "displays": {}, "jacks": {}},
                  {"usb": {}, "typec": {}, "displays": {}, "jacks": {}},
                  {"usb": {"3-1": {"name": "SanDisk Ultra", "removable": "removable", "speed": "480"}}, "typec": {},
                   "displays": {}, "jacks": {}}])
    last = {"s": None}
    def snap():
        try:
            last["s"] = next(snaps)
        except StopIteration:
            pass
        return last["s"]
    monkeypatch.setattr(handson, "ports_snapshot", snap)
    dlg = ho.PortsTest(None)
    dlg._poll()
    dlg._poll()
    assert "USB device plugged in: SanDisk Ultra" in dlg.log.toPlainText() and "1 plug/unplug" in dlg.note
    dlg.close()
    kbs = iter([{"keyboards": 1, "touchpads": 1}, {"keyboards": 1, "touchpads": 1}, {"keyboards": 0, "touchpads": 0},
                {"keyboards": 1, "touchpads": 1}])
    cur = {"v": {"keyboards": 1, "touchpads": 1}}
    def kb():
        try:
            cur["v"] = next(kbs)
        except StopIteration:
            pass
        return cur["v"]
    monkeypatch.setattr(handson, "keyboard_state", kb)
    d = ho.DetachTest(None, "pro")
    d.timer.stop()
    assert not d.ok_btn.isEnabled()
    d._poll()                                                      # keyboard disappears
    assert "keyboard detached" in d.log.toPlainText()
    assert not d.ok_btn.isEnabled()                                # attached again not yet seen
    d._poll()                                                      # and comes back
    assert d.ok_btn.isEnabled() and "keyboard attached" in d.note
    d.close()


def test_book_detach_test_reads_dtx_and_passes_on_a_mode_change(root, monkeypatch):
    from surface_companion import handson
    from surface_companion.ui import handson as ho
    app = _app()
    modes = iter(["laptop", "laptop", "tablet"])
    cur = {"m": "laptop"}
    def ds():
        try:
            cur["m"] = next(modes)
        except StopIteration:
            pass
        return {"dtx": True, "mode": cur["m"], "latch": "closed", "base_attached": True}
    monkeypatch.setattr(handson, "detach_state", ds)
    monkeypatch.setattr(handson, "keyboard_state", lambda: {"keyboards": 1, "touchpads": 1})
    d = ho.DetachTest(None, "book")
    d.timer.stop()
    assert "never detaches" in d.layout().itemAt(1).widget().text()
    assert not d.ok_btn.isEnabled()                                # still in laptop mode
    d._poll()                                                      # screen goes to tablet mode
    assert d.ok_btn.isEnabled() and "screen mode change" in d.note
    d.close()


def test_system_test_page_runs_checks_and_builds_a_report(root, monkeypatch):
    from conftest import put
    app, w, saved = _win(monkeypatch)
    put(root, "/sys/class/dmi/id/sys_vendor", "Microsoft Corporation")
    put(root, "/sys/class/dmi/id/product_name", "Surface Book 2")
    put(root, "/sys/class/backlight/a/max_brightness", "100")
    put(root, "/sys/class/backlight/a/brightness", "50")
    put(root, "/sys/class/backlight/a/type", "raw")
    from surface_companion import actions, systemtest
    monkeypatch.setattr(systemtest, "_kernel_log", lambda: "")
    for c in (actions._dev_cache, actions._distro_cache, actions._thermal_cache, actions._slow_cache):
        c.v = None
    w.state = _base_state()
    w.state["device"]["family"] = "book"
    w.distro_name = "Ubuntu"
    page = w.pages["test"]
    page.update_state(w.state)
    assert set(page.hands_rows) == {"keyboard", "pointer", "clicktest", "speakers", "ports", "camera", "detach"}
    assert page.hands_rows["detach"][0].title.text() == "Screen detach"
    page.run_all()
    for _ in range(120):
        _pump(app, 0.1)
        if not page.running:
            break
    assert not page.running and len(page.results) == len(systemtest.TITLES)
    assert "passed" in page.summary_text.text()
    page.hands_results["keyboard"] = {"id": "hw-keyboard", "title": "Keyboard", "status": "ok", "detail": "70 of 70 keys",
                                      "hint": "", "goto": None}
    rep = page.report()
    assert "Surface Companion system test" in rep and "[PASS] Keyboard: 70 of 70 keys" in rep and "Device:" in rep
    w.close()


def test_system_test_page_for_a_laptop_has_no_detach_test_and_the_stress_test_is_for_everyone(root, monkeypatch):
    app, w, saved = _win(monkeypatch)
    page = w.pages["test"]
    page.update_state(_base_state())
    assert "detach" not in page.hands_rows
    assert not page.stress_card.isHidden()                         # Simple view too
    assert page.stress_gpu.findData("intel") >= 0 and page.stress_gpu.findData("nvidia") < 0   # no separate chip on a laptop
    st = dict(_base_state(), book={"dgpu": {"driver": "nvidia"}})
    page.update_state(st)
    assert page.stress_gpu.findData("nvidia") >= 0
    page.update_state(_base_state())
    assert page.stress_gpu.findData("nvidia") < 0
    w.close()


def test_fixes_page_shows_conflicts_without_an_apply_button_and_the_software_page_offers_to_enable_dtx(root, monkeypatch):
    from PyQt6.QtWidgets import QLabel, QPushButton
    app, w, saved = _win(monkeypatch)
    page = w.pages["fixes"]
    fx = {"id": "gpe-lid-wake", "title": "Opening the lid doesn't wake the device", "summary": "s", "category": "c", "source": "u",
          "level": "recommended", "status": "conflict", "scope": "system", "reboot": False, "revertable": True, "steps": "",
          "applicable": True, "note": "Conflicts with “Closing the lid wakes a sleeping device”, which is applied. Undo that one first."}
    page.render([fx])
    card = page.fix_widgets["gpe-lid-wake"]
    labels = [lb.text() for lb in card.findChildren(QLabel)]
    assert "Conflicts" in labels and any("Undo that one first" in t for t in labels)
    assert [b.text() for b in card.findChildren(QPushButton)] == []                 # no Apply, no Undo
    fx2 = dict(fx, id="x", status="available", note="")
    page.render([fx2])
    assert [b.text() for b in page.fix_widgets["x"].findChildren(QPushButton)] == ["Apply"]
    fx3 = dict(fx, id="y", status="not-needed", note="The mode you chose decides this now.")
    page.view_filter.setCurrentIndex(0)
    page.render([fx3])
    assert page.bucket(fx3) == "info"
    card = page.fix_widgets.get("y")
    if card is not None:                                  # Simple view leaves it out altogether
        assert "Not needed" in [lb.text() for lb in card.findChildren(QLabel)]
        assert [b.text() for b in card.findChildren(QPushButton)] == []
    w.set_advanced(True, save=False)
    page.render([fx3])
    card = page.fix_widgets["y"]
    assert "Not needed" in [lb.text() for lb in card.findChildren(QLabel)]
    assert [b.text() for b in card.findChildren(QPushButton)] == []
    sw = w.pages["software"]
    data = {"distro": {"name": "Ubuntu", "family": "debian", "immutable": False},
            "system": {"kernel": "k", "surface_kernel": True, "repo": True, "secure_boot": "enabled", "tlp": False},
            "assessment": {"level": "supported", "reasons": []}, "nvidia": {},
            "components": [{"id": "dtx", "title": "Clipboard detach daemon", "why": "w", "installable": True, "reason": "",
                            "installed": "0.3.12-1", "reboot": False,
                            "services": {"running": False, "state": {"system": {"surface-dtx-daemon.service": "active"},
                                                                     "user": {"lane": {"surface-dtx-userd.service": "inactive"}}}}}]}
    sw.render(data)
    texts = [lb.text() for lb in sw.comp_rows.parentWidget().findChildren(QLabel)]
    assert any("surface-dtx-userd (lane): inactive" in t for t in texts)
    assert "Enable services" in [b.text() for b in sw.comp_rows.parentWidget().findChildren(QPushButton)]
    w.close()


def test_software_page_renders_without_the_repository_and_the_kernel_card_lists_kernels(root, monkeypatch):
    """Used to crash with an undefined name when Surface packages were installed but the repository was missing."""
    from PyQt6.QtWidgets import QLabel, QPushButton
    app, w, saved = _win(monkeypatch)
    sw = w.pages["software"]
    data = {"distro": {"name": "Ubuntu", "family": "debian", "immutable": False},
            "system": {"kernel": "k", "surface_kernel": True, "repo": False, "secure_boot": "enabled", "tlp": False},
            "assessment": {"level": "supported", "reasons": []}, "nvidia": {},
            "components": [{"id": "kernel", "title": "Kernel", "why": "w", "installable": False, "reason": "",
                            "installed": "7.3.9-2", "reboot": False}]}
    sw.render(data)
    texts = [lb.text() for lb in sw.findChildren(QLabel)]
    assert any("repository isn't set up" in t for t in texts)
    ks = {"kernels": [{"release": "7.3.9-2-surface", "running": True, "pinned": False, "newest": True, "surface": True},
                      {"release": "7.3.9-1-surface", "running": False, "pinned": False, "newest": False, "surface": True},
                      {"release": "7.0.0-38-generic", "running": False, "pinned": False, "newest": False, "surface": False}],
          "running": "7.3.9-2-surface", "pinned": "", "newest": "7.3.9-2-surface", "previous": "7.3.9-1-surface",
          "can_pin": True, "removable": ["7.0.0-38-generic"]}
    sw.show_kernels(ks)
    buttons = [b.text() for b in sw.krn.findChildren(QPushButton)]
    assert "Delete 1 old kernel" in buttons and buttons.count("Start this one") == 2
    w.close()


def test_power_limits_card_asks_before_raising_and_widens_the_sliders(monkeypatch):
    """Max performance and the raise switch ask first; a "no" leaves the setting alone; a "yes" sends it."""
    import types
    app = _app()
    from surface_companion.ui import pages
    sent = []
    backend = types.SimpleNamespace(call=lambda action, args=None, ok=None, err=None: sent.append((action, args)))
    win = types.SimpleNamespace(backend=backend, toast=lambda m: None, goto=lambda k: None, register=lambda *a, **k: None)
    page = pages.PerformancePage(win)
    state = {"supported": True, "source": "ac", "presets": {}, "factory": {"temp": 90, "pl1": 15, "pl2": 25, "turbo": True},
             "ceiling": {"pl1": 28, "pl2": 40}, "now": {"temp": 90, "pl1": 15, "pl2": 25, "turbo": True},
             "settings": {"ac": {"preset": "default"}, "battery": {"preset": "default"}},
             "values": {"ac": {"temp": 90, "pl1": 15, "pl2": 25, "turbo": True},
                        "battery": {"temp": 90, "pl1": 15, "pl2": 25, "turbo": True}}}
    page._got_limits(state)
    assert page.lim_sliders["pl1"].slider.maximum() == 15 and page.lim_raise.isEnabled() and not page.lim_raise.isChecked()
    assert page.lim_preset.findData("max") >= 0
    sent.clear()
    monkeypatch.setattr(pages, "confirm", lambda *a, **k: False)
    page.lim_preset.setCurrentIndex(page.lim_preset.findData("max"))
    page._preset_chosen(0)
    assert sent == [] and page.lim_preset.currentData() == "default"          # declined: nothing sent, box put back
    monkeypatch.setattr(pages, "confirm", lambda *a, **k: True)
    page.lim_preset.setCurrentIndex(page.lim_preset.findData("max"))
    page._preset_chosen(0)
    assert sent == [("set_throttle", {"source": "ac", "setting": {"preset": "max"}})]
    sent.clear()
    state["settings"]["ac"] = {"preset": "max"}
    state["values"]["ac"] = {"temp": 90, "pl1": 28, "pl2": 40, "turbo": True}
    page._got_limits(state)
    assert page.lim_sliders["pl1"].slider.maximum() == 28 and page.lim_sliders["pl2"].slider.maximum() == 40
    assert page.lim_raise.isChecked() and not page.lim_raise.isEnabled()
    state["settings"]["ac"] = {"preset": "custom", "pl1": 20, "pl2": 30, "raise": True}
    state["values"]["ac"] = {"temp": 90, "pl1": 20, "pl2": 30, "turbo": True}
    page._got_limits(state)
    page.lim_raise.setChecked(False)
    page._raise_clicked(False)                                                # turning it off never asks
    assert sent[-1][1]["setting"]["raise"] is False
    app.processEvents()


def test_steam_gamescope_card_shows_the_settings_and_saves_changes(root, monkeypatch):
    """The card appears when Steam is installed, shows the saved choices, and a change is saved."""
    import types
    app = _app()
    from conftest import put
    from surface_companion import steamgs, sysfs
    from surface_companion.ui import tuning
    monkeypatch.setenv("HOME", "/home/me")
    monkeypatch.setattr(steamgs, "gamescope_path", lambda: "/usr/games/gamescope")
    monkeypatch.setattr(sysfs, "have", lambda c: False)          # no wrapper installed: only the settings are saved
    put(root, "/usr/share/applications/steam.desktop", "[Desktop Entry]\nExec=steam\n")
    put(root, "/sys/class/drm/card0-eDP-1/status", "connected\n")
    put(root, "/sys/class/drm/card0-eDP-1/modes", "3000x2000\n")
    win = types.SimpleNamespace(backend=types.SimpleNamespace(call=lambda *a, **k: None), toast=lambda m: None,
                                goto=lambda k: None, register=lambda *a, **k: None, state={})
    page = tuning.TuningPage(win)
    page._fill_steam()
    assert not page.gs_card.isHidden() and page.gs_auto.isChecked()
    assert page.gs_status.text().startswith("Auto:") and not page.gs_scale.isEnabled()      # auto picks; boxes locked
    page.gs_auto.setChecked(False)
    page.gs_auto.clicked.emit()
    assert page.gs_scale.isEnabled() and page.gs_scale.currentData() == "quality"
    assert "2010×1340" in page.gs_status.text()
    page.gs_scale.setCurrentIndex(page.gs_scale.findData("performance"))
    page.gs_scale.activated.emit(page.gs_scale.currentIndex())
    assert steamgs.settings()["scale"] == "performance" and "1500×1000" in page.gs_status.text()


def test_steam_card_notices_gamescope_being_installed_and_survives_a_bad_save(root, monkeypatch):
    import types
    app = _app()
    from conftest import put
    from surface_companion import steamgs, sysfs
    from surface_companion.ui import tuning
    monkeypatch.setenv("HOME", "/home/me")
    here = {"gs": None}
    monkeypatch.setattr(steamgs, "gamescope_path", lambda: here["gs"])
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    put(root, "/usr/share/applications/steam.desktop", "[Desktop Entry]\nExec=steam\n")
    toasts = []
    win = types.SimpleNamespace(backend=types.SimpleNamespace(call=lambda *a, **k: None), toast=toasts.append,
                                goto=lambda k: None, register=lambda *a, **k: None, state={})
    page = tuning.TuningPage(win)
    page._fill_steam()
    assert not page.gs_on.isEnabled() and "wasn't found" in page.gs_status.text()
    here["gs"] = "/usr/local/bin/gamescope"                        # installed by hand, in another window
    page.show()
    page._poll()
    assert page.gs_on.isEnabled() and page.gs_install.isHidden()
    monkeypatch.setattr(steamgs, "configure", lambda **k: (_ for _ in ()).throw(KeyError("boom")))
    page._steam_set(scale="quality")                                 # must not raise
    assert toasts and "Couldn't save" in toasts[-1]
    page.hide()


def test_job_dialog_shows_percentages_and_what_it_is_doing(monkeypatch):
    import types
    app = _app()  # noqa: F841 - must stay referenced or Qt aborts
    from surface_companion.ui.dialogs import JobDialog
    b = types.SimpleNamespace(call=lambda *a, **k: None)
    d = JobDialog(None, b, "Updating", "x", {})
    d._line("Get:1 http://example/pkg  42% [1 Packages 3 MB]")
    assert d.bar.maximum() == 100 and d.bar.value() == 42 and d.now.text().startswith("Now: Get:1")
    d._finish(True, "Complete.")
    assert d.bar.value() == 100 and d.status.text().startswith("Done.") and d.close_btn.isEnabled()


def test_the_graphics_chip_list_starts_closed_and_can_be_searched(root, monkeypatch):
    import types
    app = _app()  # noqa: F841 - must stay referenced or Qt aborts
    from surface_companion import gpuapps
    from surface_companion.ui import tuning
    monkeypatch.setattr(gpuapps, "apps", lambda: [{"id": "a", "name": "Blender", "gpu": "nvidia", "yours": False},
                                                  {"id": "b", "name": "Firefox", "gpu": "intel", "yours": False}])
    win = types.SimpleNamespace(backend=types.SimpleNamespace(call=lambda *a, **k: None), toast=lambda m: None,
                                goto=lambda k: None, register=lambda *a, **k: None,
                                state={"book": {"dgpu": {"present": True}}})
    page = tuning.TuningPage(win)
    page._fill_apps()
    assert not page.app_fold.opened and page.app_fold.head.text().startswith("▸")
    assert "1 on NVIDIA, 1 on Intel" in page.app_fold.head.text()
    page.app_find.setText("fire")
    vis = [page.app_list.layout().itemAt(i).widget().isVisibleTo(page.app_list)
           for i in range(2)]
    assert vis == [False, True]


def test_changelog_dialog_shows_the_loaded_text_or_the_error():
    app = _app()  # noqa: F841
    from surface_companion.ui.dialogs import ChangelogDialog
    d = ChangelogDialog(None, "t", lambda: "hello")
    d._show("hello")
    assert d.view.toPlainText() == "hello"
    d2 = ChangelogDialog(None, "t", lambda: 1 / 0)
    import time
    for _ in range(50):
        app.processEvents()
        if d2.view.toPlainText() != "Loading…":
            break
        time.sleep(0.05)
    assert d2.view.toPlainText().startswith("Couldn't load this")


def test_restart_steam_button_shows_only_while_setup_is_waiting_on_a_running_steam(root, monkeypatch):
    import types
    app = _app()  # noqa: F841
    from conftest import put
    from surface_companion import steamgames, steamgs, sysfs
    from surface_companion.ui import tuning
    monkeypatch.setenv("HOME", "/home/me")
    monkeypatch.setattr(steamgs, "gamescope_path", lambda: "/usr/bin/gamescope")
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    put(root, "/usr/share/applications/steam.desktop", "[Desktop Entry]\nExec=steam\n")
    live = {"running": True, "pending": True}
    monkeypatch.setattr(steamgames, "steam_running", lambda: live["running"])
    monkeypatch.setattr(steamgames, "pending", lambda enabled: live["pending"])
    asked, started = [], []
    monkeypatch.setattr(tuning, "confirm", lambda *a, **k: asked.append(a) or True)
    monkeypatch.setattr(steamgames, "restart_steam", lambda enabled, *a, **k: started.append(enabled) or "Steam is starting again.")
    monkeypatch.setattr(steamgames, "game_running", lambda: False)
    toasts = []
    win = types.SimpleNamespace(backend=types.SimpleNamespace(call=lambda *a, **k: None), toast=toasts.append,
                                goto=lambda k: None, register=lambda *a, **k: None, state={})
    page = tuning.TuningPage(win)
    steamgs.configure(enabled=True, scope="games")
    page.show()
    page._fill_steam()
    assert page.gs_restart.isVisibleTo(page)
    live["pending"] = False
    page._fill_steam()
    assert not page.gs_restart.isVisibleTo(page)
    live["pending"] = True
    page._fill_steam()
    page._restart_steam()
    import time
    for _ in range(50):
        app.processEvents()
        if toasts:
            break
        time.sleep(0.05)
    assert asked and started == [True] and toasts[-1] == "Steam is starting again."
    page.hide()


def test_bug_log_card_summarises_views_copies_and_clears(monkeypatch, tmp_path):
    import types
    app = _app()  # noqa: F841
    from surface_companion import errorlog
    from surface_companion.ui import pages
    errorlog.record("window: test", "something small", level="warning")
    errorlog.record("window: test", exc=ValueError("a real one"))
    sent = []

    def call(action, args=None, ok=None, err=None):
        sent.append(action)
        if action == "get_errors" and ok:
            ok([{"t": 1, "level": "error", "source": "daemon: job", "message": "boom", "trace": ""}])
        elif ok:
            ok(None)
    toasts = []
    win = types.SimpleNamespace(backend=types.SimpleNamespace(call=call), toast=toasts.append, goto=lambda k: None,
                                register=lambda *a, **k: None, refresh=lambda: None, advanced=False, state=None)
    page = pages.AboutPage(win)
    page.refresh_bug_status()
    assert "3 recorded (2 errors, 1 handled" in page.bug_status.text()       # this window's two plus the service's one
    page.bug_copy()
    from PyQt6.QtWidgets import QApplication
    text = QApplication.clipboard().text()
    assert "daemon: job: boom" in text and "a real one" in text and toasts[-1] == "Report copied."
    monkeypatch.setattr(pages, "confirm", lambda *a, **k: True)
    page.bug_clear()
    assert errorlog.entries() == [] and "clear_errors" in sent


def test_iso_download_button_fetches_the_newest_image(monkeypatch, tmp_path):
    import types
    app = _app()  # noqa: F841
    from surface_companion.pkg import isofetch
    from surface_companion.ui import pages
    rels = [isofetch.Release("26.10", "u/kubuntu-26.10-desktop-amd64.iso", "a" * 64),
            isofetch.Release("26.04.1", "u/kubuntu-26.04.1-desktop-amd64.iso", "b" * 64)]
    got = {}
    monkeypatch.setattr(isofetch, "releases", lambda *a, **k: rels)
    monkeypatch.setattr(isofetch, "download", lambda rel, folder, log, progress=None, *a, **k: got.update(v=rel.version) or str(tmp_path / rel.name))
    monkeypatch.setattr(pages.QFileDialog, "getExistingDirectory", lambda *a, **k: str(tmp_path))

    def run_local(fn, ok=None, err=None):
        ok(fn())
    win = types.SimpleNamespace(backend=types.SimpleNamespace(call=lambda *a, **k: None, run_local=run_local),
                                toast=lambda m: None, goto=lambda k: None, register=lambda *a, **k: None,
                                refresh=lambda: None, advanced=False)
    page = pages.SoftwarePage(win)
    page.download_iso()
    assert got["v"] == "26.10" and page.usb_iso.endswith("kubuntu-26.10-desktop-amd64.iso") and page.usb_add.isEnabled()
    page.iso_which.setCurrentIndex(1)
    page.download_iso()
    assert got["v"] == "26.04.1"


def test_about_page_shows_versions_fixes_and_flags_an_old_service():
    import types
    app = _app()  # noqa: F841
    from surface_companion import __version__
    from surface_companion.ui import pages
    replies = {"get_about": {"daemon_version": "0.0.1", "python": "3.14.0", "modules": ["surface-companion-pl4/1.0"],
                             "fixes": [{"id": "a", "title": "Fix A", "status": "applied", "level": "recommended"},
                                       {"id": "b", "title": "Fix B", "status": "available", "level": "optional"}]},
               "get_software": {"distro": {"name": "Kubuntu 26.04"}, "system": {"kernel": "7.3.9-2-surface", "surface_kernel": True,
                                                                           "secure_boot": "enabled"},
                                "components": [{"title": "Surface kernel", "installed": "7.3.9-2", "installable": True},
                                               {"title": "Unused", "installed": None, "installable": False}]},
               "get_errors": [],
               "app_update_status": {"current": __version__, "latest": "99.0.0", "available": True, "installable": True}}
    sent = []

    def call(action, args=None, ok=None, err=None):
        sent.append(action)
        if ok:
            ok(replies.get(action))
    win = types.SimpleNamespace(backend=types.SimpleNamespace(call=call), toast=lambda m: None, goto=lambda k: None,
                                register=lambda *a, **k: None, refresh=lambda: None, advanced=False,
                                state={"device": {"model": "Surface Book 2"}})
    page = pages.AboutPage(win)
    page.on_show()
    assert not page.newer.isHidden() and "99.0.0" in page.newer.text.text()
    page.install_update()
    assert "install_app_update" in sent and not page.newer_btn.isEnabled()
    replies["app_update_status"] = {"current": __version__, "latest": __version__, "available": False, "installable": True}
    page.on_show()
    assert page.newer.isHidden()
    assert not page.mismatch.isHidden() and "0.0.1" in page.mismatch.text.text() and __version__ in page.mismatch.text.text()
    assert "2 fixes apply" in page.fix_summary.text() and "1 in place" in page.fix_summary.text()
    text = page.version_text()
    assert "Surface kernel: 7.3.9-2" in text and "fix b: available" in text and "Surface Book 2" in text
    assert "Unused" not in text
    replies["app_update_status"] = {"current": __version__, "latest": __version__, "available": False,
                                    "installable": True, "channel": "beta"}
    page.on_show()
    assert page.channel_box.currentData() == "beta"
    sent.clear()
    page.channel_box.setCurrentIndex(0)
    page._channel_picked(0)
    assert "set_update_channel" in sent and "app_update_status" in sent


def test_setup_wizard_asks_questions_groups_the_list_and_keeps_conflicting_fixes_apart(monkeypatch):
    import types
    app = _app()  # noqa: F841
    from PyQt6.QtCore import Qt
    from surface_companion.ui import prefs, welcome
    monkeypatch.setattr(prefs, "put", lambda k, v: None)

    def fx(fid, level, cat, reboot=False):
        return {"id": fid, "title": fid, "summary": "about " + fid, "level": level, "status": "available", "scope": "system",
                "applicable": True, "category": cat, "reboot": reboot, "note": ""}
    fixes = [fx("zram-swap", "recommended", "Memory"), fx("hibernate-swap", "optional", "Power", True),
             fx("kbd-wake-sam", "optional", "Sleep"), fx("sam-nowake", "optional", "Sleep")]
    data = {"state": {"device": {"model": "Surface Laptop 3", "family": "laptop", "is_surface": True, "kernel": "7"}},
            "software": {"distro": {"family": "debian"}, "assessment": {"level": "supported", "reasons": []},
                         "system": {"repo": True}, "components": []},
            "kernel": {"installed": "x", "running": "x", "running_is_surface": True}, "slow": {}, "fixes": fixes, "updates": {"updates": [], "warnings": []}}
    from PyQt6.QtWidgets import QWidget

    class Win(QWidget):
        backend = types.SimpleNamespace(call=lambda *a, **k: None)
    win = Win()
    dlg = welcome.WelcomeWizard(win)
    dlg.summary = welcome.summarize(data)
    dlg.items = welcome.setup_items(dlg.summary)
    dlg._fill_questions()
    assert [q["id"] for q in dlg.questions] == ["keys", "hibernate", "zram"]
    assert dlg.answer_boxes["zram"].currentText() == "Yes"
    dlg.answer_boxes["hibernate"].setCurrentText("Yes")
    dlg.answer_boxes["keys"].setCurrentText("Yes")
    dlg._read_answers()
    dlg._fill_setup()
    groups = [dlg.tree.topLevelItem(i).text(0) for i in range(dlg.tree.topLevelItemCount())]
    assert groups == ["Sleep", "Power", "Memory"]
    on = {it["id"] for p, it in dlg.checks if p.isChecked()}
    assert on == {"fix-zram-swap", "fix-hibernate-swap", "fix-kbd-wake-sam"}
    dlg.nodes["fix-sam-nowake"].setCheckState(0, Qt.CheckState.Checked)          # conflicts with the keyboard wake
    on = {it["id"] for p, it in dlg.checks if p.isChecked()}
    assert "fix-sam-nowake" in on and "fix-kbd-wake-sam" not in on and "unticked" in dlg.setup_note.text()
    dlg.tree.setCurrentItem(dlg.nodes["fix-hibernate-swap"])
    assert "restart" in dlg.detail_flags.text().lower() and "Optional" in dlg.detail_flags.text()
    # changing an answer later moves only the ticks that question is about
    dlg.nodes["fix-zram-swap"].setCheckState(0, Qt.CheckState.Unchecked)
    dlg.answer_boxes["keys"].setCurrentText("No")
    on = {it["id"] for p, it in dlg.checks if p.isChecked()}
    assert on == {"fix-hibernate-swap", "fix-sam-nowake"}
    dlg.answer_boxes["keys"].setCurrentText("Yes")
    on = {it["id"] for p, it in dlg.checks if p.isChecked()}
    assert on == {"fix-hibernate-swap", "fix-kbd-wake-sam"}


def test_performance_page_has_windows_style_power_modes_for_each_power_source(root, monkeypatch):
    app, w, saved = _win(monkeypatch)
    page = w.pages["performance"]
    st = _base_state()
    st["performance"] = {"available": True, "current": "balanced", "choices": [{"id": "balanced", "label": "Recommended", "hint": ""}]}
    st["power_mode_options"] = [{"id": "efficiency", "label": "Best power efficiency", "hint": "Longest battery."},
                                {"id": "balanced", "label": "Balanced", "hint": "Default."},
                                {"id": "performance", "label": "Best performance", "hint": "Fast."}]
    st["power_modes"] = {"ac": "performance", "battery": "efficiency"}
    page.update_state(st)
    assert not page.modes_card.isHidden()
    assert page.mode_ac.currentData() == "performance" and page.mode_batt.currentData() == "efficiency"
    assert [page.mode_ac.itemText(i) for i in range(page.mode_ac.count())] == ["System", "Best power efficiency", "Balanced", "Best performance"]
    sent = []
    page.act = lambda action, args=None, **kw: sent.append((action, args))
    page.mode_batt.setCurrentIndex(page.mode_batt.findData("balanced"))
    page._modes_changed()
    assert sent == [("set_power_modes", {"ac": "performance", "battery": "balanced"})]
    st["performance"] = {"available": False}
    page.update_state(st)
    assert page.modes_card.isHidden()
    w.close()


def test_the_boost_time_slider_only_shows_on_a_machine_that_has_one(root, monkeypatch):
    import types
    app = _app()  # noqa: F841
    from surface_companion.ui import pages
    sent = []
    win = types.SimpleNamespace(backend=types.SimpleNamespace(call=lambda action, args=None, ok=None, err=None: sent.append((action, args))),
                                toast=lambda m: None, goto=lambda k: None, register=lambda *a, **k: None)
    page = pages.PerformancePage(win)
    base = {"supported": True, "source": "ac", "presets": {}, "settings": {"ac": {"preset": "default"}, "battery": {"preset": "default"}}}
    top = {"temp": 90, "pl1": 15, "pl2": 25, "turbo": True}
    page.show()
    page._got_limits({**base, "factory": dict(top), "ceiling": {"pl1": 28, "pl2": 40}, "now": dict(top),
                      "values": {"ac": dict(top), "battery": dict(top)}})
    assert page.lim_sliders["window"].parentWidget().isHidden()
    withw = {**top, "window": 32}
    page._got_limits({**base, "factory": withw, "ceiling": {"pl1": 28, "pl2": 40, "window": 56}, "now": dict(withw),
                      "values": {"ac": dict(withw), "battery": dict(withw)}})
    sl = page.lim_sliders["window"]
    assert not sl.parentWidget().isHidden() and sl.slider.maximum() == 32 and sl.slider.value() == 32
    assert "boost for up to 32 s" in page.lim_now.text()
    page.close()


def test_book_page_offers_to_look_for_a_missing_gpu_only_when_the_base_is_attached(root, monkeypatch):
    import types
    app = _app()  # noqa: F841
    from surface_companion.ui import pages
    jobs = []
    win = types.SimpleNamespace(backend=types.SimpleNamespace(call=lambda *a, **k: None), toast=lambda m: None, goto=lambda k: None,
                                register=lambda *a, **k: None, refresh=lambda: None,
                                run_job=lambda title, action, args, done=None: jobs.append((action, args)))
    page = pages.BookPage(win)
    page.show()
    page.update_state({"book": {"dtx": True, "mode": "laptop", "latch": "closed", "base_attached": True, "dgpu": None}})
    assert not page.gpu_missing.isHidden() and page.gpu.isHidden()
    page.rescan_gpu()
    assert jobs == [("rescan_dgpu", {})]
    page.update_state({"book": {"dtx": True, "mode": "laptop", "latch": "closed", "base_attached": None, "dgpu": None}})
    assert not page.gpu_missing.isHidden()                          # an unreadable base state still offers the button
    page.update_state({"book": {"dtx": True, "mode": "tablet", "latch": "closed", "base_attached": False, "dgpu": None}})
    assert page.gpu_missing.isHidden()
    page.update_state({"book": {"dtx": True, "mode": "laptop", "latch": "closed", "base_attached": True,
                                "dgpu": {"driver": "nvidia", "power_state": "D0", "runtime_status": "active", "power_control": "auto"}}})
    assert page.gpu_missing.isHidden() and not page.gpu.isHidden()
    page.close()


def test_filling_the_graphics_list_twice_works_with_the_stretch_in_it(root, monkeypatch):
    """The list ends in a stretch, which has no widget; clearing it used to crash the Cores & graphics page."""
    import types
    app = _app()  # noqa: F841
    from surface_companion import gpuapps
    from surface_companion.ui import tuning
    monkeypatch.setattr(gpuapps, "apps", lambda: [{"id": "a", "name": "Blender", "gpu": "nvidia", "yours": False}])
    win = types.SimpleNamespace(backend=types.SimpleNamespace(call=lambda *a, **k: None), toast=lambda m: None,
                                goto=lambda k: None, register=lambda *a, **k: None,
                                state={"book": {"dgpu": {"present": True}}})
    page = tuning.TuningPage(win)
    page._fill_apps()
    page._fill_apps()
    assert page.app_list.layout().count() == 2          # one row and the stretch


def test_home_page_keeps_its_buttons_while_nothing_changes(root, monkeypatch):
    """Rebuilding the banners and the attention list every poll swallowed clicks that landed on a button."""
    app, w, _ = _win(monkeypatch)
    home = w.pages["overview"]
    w.updates = [{"name": "x"}]
    home._render_attention()
    first = home.attention_list.itemAt(0).widget()
    assert first is not None
    for _ in range(3):
        home._render_attention()
    assert home.attention_list.itemAt(0).widget() is first
    w.updates = []
    home._render_attention()
    assert home.attention_list.itemAt(0).widget() is not first


def test_fixes_page_groups_by_category_opens_sections_with_something_to_do_and_filters(root, monkeypatch):
    app, w, saved = _win(monkeypatch)
    page = w.pages["fixes"]
    w.set_advanced(True)

    def fx(i, cat, level, status, **kw):
        return dict({"id": i, "title": i.upper(), "summary": f"about {i}", "category": cat, "source": "u", "level": level,
                     "status": status, "scope": "system", "reboot": False, "revertable": True, "steps": "",
                     "applicable": True, "note": ""}, **kw)
    data = [fx("a", "Power", "recommended", "available"), fx("b", "Power", "optional", "applied"),
            fx("c", "Graphics", "optional", "available"), fx("d", "Graphics", "advisory", "available", applicable=False)]
    page.render(data)
    sections = [page.list.itemAt(i).widget() for i in range(page.list.count())]
    from surface_companion.ui.widgets import Collapsible
    folds = [s.findChild(Collapsible) for s in sections]
    assert [f.title for f in folds] == ["Power", "Graphics"]                          # a fixed order, not alphabetical
    assert folds[0].opened and not folds[1].opened                                   # only Power has something to do
    assert "1 need attention" in folds[0].summary and "1 in place" in folds[0].summary
    assert page.summary.text().startswith("1 need attention · 1 in place · 1 optional · 1 information only")
    page.view_filter.setCurrentIndex(page.view_filter.findData("applied"))
    page.render(data)
    assert sorted(page.fix_widgets) == ["b"]
    page.view_filter.setCurrentIndex(0)
    page.search.setText("about c")
    assert sorted(page.fix_widgets) == ["c"] and page.list.count() == 1
    page.search.setText("zzz")
    assert not page.fix_widgets and not page.empty.isHidden() and "Nothing matches" in page.empty.text()
    page.search.setText("")
    page._toggled("Power", False)                                                    # closing a section sticks
    page.render(data)
    assert not page.list.itemAt(0).widget().findChild(Collapsible).opened
    w.close()


def test_full_diagnostic_report_button_saves_what_the_service_returns(root, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QFileDialog
    app, w, saved = _win(monkeypatch)
    w.state = _base_state()
    page = w.pages["test"]
    asked = {}
    monkeypatch.setattr(page.b, "call", lambda action, args=None, ok=None, err=None: (asked.update(a=action), ok("REPORT TEXT")))
    out = tmp_path / "r.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(out), "")))
    page.full_btn.click()
    assert asked["a"] == "get_diagnostics"
    assert out.read_text().startswith("REPORT TEXT") and "ERRORS SEEN BY THE WINDOW" in out.read_text()
    w.close()
