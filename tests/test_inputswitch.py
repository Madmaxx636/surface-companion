"""A built-in keyboard or touchpad that KDE has switched off: found, reported and switched back on."""
import subprocess
import time

import pytest

from conftest import put
from surface_companion import sysfs
from surface_companion.hw import inputswitch
from surface_companion.ui import desktopnotify

# a Surface Book 2, an external keyboard, a touchscreen and somebody's Bluetooth keyboard
DEVICES = """I: Bus=0003 Vendor=045e Product=0922 Version=0111
N: Name="Microsoft Surface Keyboard"
H: Handlers=sysrq kbd event3 leds

I: Bus=0003 Vendor=045e Product=0922 Version=0111
N: Name="Microsoft Surface Keyboard"
H: Handlers=kbd event4

I: Bus=0003 Vendor=045e Product=0922 Version=0111
N: Name="Microsoft Surface Keyboard Touchpad"
H: Handlers=mouse0 event5

I: Bus=0003 Vendor=046d Product=c31c Version=0110
N: Name="Logitech USB Keyboard"
H: Handlers=sysrq kbd event6 leds

I: Bus=0000 Vendor=045e Product=0984 Version=0100
N: Name="IPTS 045E:0984 Touchscreen"
H: Handlers=mouse2 event7

I: Bus=0005 Vendor=045e Product=0800 Version=0100
N: Name="Sam's Surface Keyboard"
H: Handlers=sysrq kbd event8 leds
"""


class KWin:
    """Stands in for busctl: event node -> [typing keyboard, touchpad, switched on]."""
    def __init__(self):
        self.state = {"event3": [True, False, False], "event4": [False, False, False], "event5": [False, True, True],
                      "event6": [True, False, False], "event7": [False, False, False], "event8": [True, False, False]}
        self.refuse = False

    def run(self, argv, timeout=10, **kw):
        out, code = "", 0
        event = argv[4].rsplit("/", 1)[-1]
        if event not in self.state:
            code = 1
        elif argv[2] == "get-property":
            out = "".join(f"b {'true' if v else 'false'}\n" for v in self.state[event])
        elif not self.refuse:
            self.state[event][2] = argv[-1] == "true"
        return subprocess.CompletedProcess(argv, code, out, "")


@pytest.fixture
def kwin(root, monkeypatch):
    put(root, "/proc/bus/input/devices", DEVICES)
    k = KWin()
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.setattr(sysfs, "run", k.run)
    monkeypatch.setattr(sysfs, "have", lambda name: True)
    return k


def test_only_the_built_in_keyboard_and_touchpad_are_reported(kwin):
    off = inputswitch.switched_off()
    assert [d["event"] for d in off] == ["event3"]          # not the external, Bluetooth or touchscreen ones
    assert inputswitch.what(off) == "keyboard"
    kwin.state["event5"][2] = False
    assert inputswitch.what(inputswitch.switched_off()) == "keyboard and touchpad"


def test_turning_it_on_reaches_every_node_of_that_name_and_nothing_else(kwin):
    assert inputswitch.turn_on() == []
    assert kwin.state["event3"][2] and kwin.state["event4"][2]
    assert not kwin.state["event6"][2] and not kwin.state["event7"][2] and not kwin.state["event8"][2]


def test_a_change_kde_refuses_is_reported_as_still_off(kwin):
    kwin.refuse = True
    assert [d["event"] for d in inputswitch.turn_on()] == ["event3"]


def test_no_answer_is_not_the_same_as_nothing_off(kwin, monkeypatch):
    kwin.state.clear()                                      # an X11 session: KWin has no such objects
    assert inputswitch.switched_off() is None
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    assert inputswitch.switched_off() is None


def test_the_health_check_row_fails_with_a_button_only_when_something_is_off(kwin):
    row = {"id": "input", "title": "Keyboard and touchpad", "status": "ok", "detail": "found", "hint": "", "goto": None}
    bad = inputswitch.annotate(row, inputswitch.switched_off())
    assert bad["status"] == "fail" and bad["fix"] == "inputs_on" and "keyboard switched off" in bad["detail"]
    assert inputswitch.annotate(row, []) == row and inputswitch.annotate(row, None) == row


def test_the_report_lists_switches_without_bluetooth_names(kwin):
    text = inputswitch.report()
    assert "OFF  keyboard  Microsoft Surface Keyboard  (event3)" in text
    assert "on   touchpad  Microsoft Surface Keyboard Touchpad  (event5)" in text
    assert "Sam's" not in text


def test_a_notification_button_does_its_own_thing(monkeypatch):
    from test_desktopnotify import Bus, _signal
    opened, did = [], []
    n = desktopnotify.Notifier(lambda: opened.append(True), bus=Bus())
    n.send("Keyboard off", "text", [("on", "Turn it on", lambda: did.append(True))])
    n.clicked(_signal(7, "on"))
    assert did == [True] and not opened
    monkeypatch.setattr(desktopnotify, "QDBusArgument", lambda value, kind: value)
    keys = desktopnotify.Notifier.arguments("t", "b", [("on", "Turn it on", None)])[5]
    assert keys == ["default", "Open", "on", "Turn it on"]


def test_the_window_says_so_once_and_offers_the_button_in_both_places(kwin, monkeypatch):
    from test_ui import _pump, _win
    from PyQt6.QtWidgets import QPushButton
    from surface_companion.ui.widgets import Pill, Row
    app, w, saved = _win(monkeypatch)
    told = []
    w.notify = lambda title, text, buttons=(): told.append((title, [b[1] for b in buttons], buttons))
    home, test = w.pages["overview"], w.pages["test"]

    def buttons(widget):
        return [b.text() for b in widget.findChildren(QPushButton) if not b.isHidden()]

    test.row_widgets["input"] = row = Row("Keyboard and touchpad", "", Pill("…", "muted"))
    test._show({"id": "input", "title": "Keyboard and touchpad", "status": "ok", "detail": "found", "hint": "",
                "goto": None})

    w._got_inputs(inputswitch.switched_off())
    w._got_inputs(inputswitch.switched_off())
    assert [(t, b) for t, b, _ in told] == [("Your Surface's keyboard is switched off", ["Turn it on", "Leave it off"])]
    assert "Turn it on" in buttons(home) and buttons(row) == ["Turn it on"]
    assert test.results["input"]["status"] == "fail"

    w.turn_inputs_on()
    end = time.monotonic() + 10         # the answer comes back from a worker thread: late in a full run it takes a while
    while "Turn it on" in buttons(home) and time.monotonic() < end:
        _pump(app, 0.1)
    assert kwin.state["event3"][2] and "Turn it on" not in buttons(home) and buttons(row) == []
    assert test.results["input"]["status"] == "ok"


def test_leave_it_off_is_remembered_until_it_has_been_on_again(kwin, monkeypatch):
    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    told = []
    w.notify = lambda title, text, buttons=(): told.append(buttons)
    w._got_inputs(inputswitch.switched_off())
    told[0][1][2]()                                         # "Leave it off"
    w._inputs_told = ""                                     # as after the next login
    w._got_inputs(inputswitch.switched_off())
    assert len(told) == 1
    w._got_inputs([])
    w._got_inputs(inputswitch.switched_off())
    assert len(told) == 2


def test_a_touchpad_switched_off_later_is_not_announced(kwin, monkeypatch):
    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    told = []
    w.notify = lambda *a, **k: told.append(a)
    kwin.state["event3"][2] = True
    kwin.state["event5"][2] = False
    w._started -= 1000                                      # long after login: probably the touchpad's own shortcut
    w._got_inputs(inputswitch.switched_off())
    assert not told and w.inputs_off
