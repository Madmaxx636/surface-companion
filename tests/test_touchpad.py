"""Reading what the touchpad sends: the device list, the event decoder and the background reader."""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import put
from surface_companion.hw import touchpad as tp

FLAT = "2e0800000000003"                  # a Surface Laptop 3 pad: position and contact, no pressure
PRESSING = "6e0800000000003"              # the same with ABS_MT_PRESSURE


def devices(*pads):
    out = ['I: Bus=0018 Vendor=045e Product=09ae Version=0100\nN: Name="Microsoft Surface 045E:09AE Keyboard"\n'
           "H: Handlers=sysrq kbd event3\nB: ABS=10000000000\n"]
    for i, (name, axes) in enumerate(pads):
        out.append(f'I: Bus=0018 Vendor=045e Product=09af Version=0100\nN: Name="{name}"\n'
                   f"H: Handlers=mouse{i} event{5 + i}\nB: PROP=5\nB: ABS={axes}\n")
    return "\n".join(out)


def test_pads_are_listed_with_whether_they_report_pressure(root):
    put(root, "/proc/bus/input/devices", devices(("Microsoft Surface 045E:09AF Touchpad", FLAT),
                                                 ("Other Touchpad", PRESSING)))
    got = tp.pads()
    assert [(p["event"], p["pressure"]) for p in got] == [("event5", False), ("event6", True)]
    assert got[0]["vendor"] == 0x045e and got[0]["product"] == 0x09af


def frame(*events):
    return [*events, (tp.EV_SYN, 0, 0)]


def down(slot, ident, x, y, tool=0):
    return [(tp.EV_ABS, tp.MT_SLOT, slot), (tp.EV_ABS, tp.MT_ID, ident), (tp.EV_ABS, tp.MT_TOOL, tool),
            (tp.EV_ABS, tp.MT_X, x), (tp.EV_ABS, tp.MT_Y, y)]


def run(decoder, events, start=10.0):
    made = []
    for i, (etype, code, value) in enumerate(events):
        press = decoder.feed(start + i / 1000, etype, code, value)
        if press:
            made.append(press)
    return made


def test_a_press_records_fingers_place_and_how_long():
    d = tp.Decoder({tp.MT_X: (0, 1000), tp.MT_Y: (0, 600)})
    events = frame(*down(0, 7, 900, 550)) + frame((tp.EV_KEY, tp.BTN_LEFT, 1)) + frame((tp.EV_KEY, tp.BTN_LEFT, 0))
    (press,) = run(d, events)
    assert press["fingers"] == 1 and press["where"] == "bottom right" and not press["palm"]
    assert press["held"] == pytest.approx(press["held"]) and press["held"] > 0
    assert tp.describe(press) == "1 finger, bottom right"


def test_two_fingers_a_palm_and_no_finger_are_told_apart():
    d = tp.Decoder()
    two = run(d, frame(*down(0, 1, 1, 1), *down(1, 2, 2, 2)) + frame((tp.EV_KEY, tp.BTN_LEFT, 1)))
    assert two[0]["fingers"] == 2 and two[0]["where"] == ""                     # no ranges, so no place
    lift = frame((tp.EV_KEY, tp.BTN_LEFT, 0), (tp.EV_ABS, tp.MT_SLOT, 0), (tp.EV_ABS, tp.MT_ID, -1),
                 (tp.EV_ABS, tp.MT_SLOT, 1), (tp.EV_ABS, tp.MT_ID, -1))
    run(d, lift)
    none = run(d, frame((tp.EV_KEY, tp.BTN_LEFT, 1)))
    assert none[0]["fingers"] == 0 and tp.describe(none[0]) == "no finger seen"
    run(d, frame((tp.EV_KEY, tp.BTN_LEFT, 0)))
    palm = run(d, frame(*down(0, 3, 5, 5, tool=tp.MT_PALM)) + frame((tp.EV_KEY, tp.BTN_LEFT, 1)))
    assert palm[0]["palm"] and "marked as a palm" in tp.describe(palm[0])


def test_a_finger_that_returns_to_the_same_spot_keeps_its_position():
    d = tp.Decoder({tp.MT_X: (0, 100), tp.MT_Y: (0, 100)})
    run(d, frame(*down(0, 1, 10, 10)) + frame((tp.EV_ABS, tp.MT_ID, -1)))
    # the kernel leaves out values that did not change since the slot was last used
    (press,) = run(d, frame((tp.EV_ABS, tp.MT_ID, 2)) + frame((tp.EV_KEY, tp.BTN_LEFT, 1)))
    assert press["where"] == "top left" and press["fingers"] == 1


def pack(events, t=100.0):
    return b"".join(tp.EVENT.pack(int(t), int((t % 1) * 1e6), etype, code, value) for etype, code, value in events)


def fifo_pad(root, axes=FLAT):
    put(root, "/proc/bus/input/devices", devices(("Microsoft Surface 045E:09AF Touchpad", axes)))
    node = root / "dev/input/event5"
    node.parent.mkdir(parents=True)
    os.mkfifo(node)
    return node


def wait(condition, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_the_reader_collects_presses_and_notices_the_pad_going_away(root):
    node = fifo_pad(root)
    watch = tp.Watch()
    assert watch.start() == {"pads": [{"name": "Microsoft Surface 045E:09AF Touchpad", "pressure": False}]}
    data = pack(frame(*down(0, 1, 1, 1)) + frame((tp.EV_KEY, tp.BTN_LEFT, 1)) + frame((tp.EV_KEY, tp.BTN_LEFT, 0))
                + frame((tp.EV_KEY, tp.BTN_LEFT, 1)) + frame((tp.EV_KEY, tp.BTN_LEFT, 0)))
    with open(node, "wb", buffering=0) as writer:
        writer.write(data[:30])                                     # an event split across two reads
        time.sleep(0.15)
        writer.write(data[30:])
        assert wait(lambda: len(watch.read()["presses"]) == 2)
        got = watch.read(since=1)
        assert [p["n"] for p in got["presses"]] == [2] and got["running"]
    assert wait(lambda: not watch.running())                        # the writer closed: the screen was detached
    assert len(watch.read()["presses"]) == 2
    watch.stop()


def test_the_reader_stops_by_itself_when_nobody_asks(root, monkeypatch):
    node = fifo_pad(root)
    monkeypatch.setattr(tp, "IDLE_STOP", 0.3)
    watch = tp.Watch()
    watch.start()
    keep = os.open(node, os.O_WRONLY)                               # so it does not stop for end of file
    try:
        assert wait(lambda: not watch.running())
    finally:
        os.close(keep)
        watch.stop()


def test_starting_says_what_is_missing(root):
    put(root, "/proc/bus/input/devices", devices())
    with pytest.raises(RuntimeError, match="No touchpad was found"):
        tp.Watch().start()
    put(root, "/proc/bus/input/devices", devices(("A Touchpad", FLAT)))
    with pytest.raises(RuntimeError, match="could be read"):
        tp.Watch().start()


def test_it_runs_on_its_own_before_the_app_is_installed():
    script = Path(tp.__file__)
    r = subprocess.run([sys.executable, str(script), "0.1"], capture_output=True, text=True, timeout=30,
                       env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    assert "Traceback" not in r.stderr and "touchpad" in r.stdout.lower(), (r.stdout, r.stderr)


def press(t, palm=False):
    return {"t": t, "palm": palm, "fingers": 1, "where": "", "n": 1}


def test_each_press_is_matched_to_its_click_or_reported_lost():
    tally = tp.Tally()
    tally.press(press(1.00))
    tally.press(press(1.20))                        # a quick second press
    tally.click(1.01, "left")
    tally.click(1.21, "right")
    tally.press(press(3.00, palm=True))             # nothing arrives for this one
    tally.click(6.00, "left")                       # and this arrives with no press: a tap
    assert tally.counts()["sent"] == 3              # waiting presses count as sent at once
    assert tally.settle(3.5) and tally.counts()["lost"] == 0          # too soon to call the third one lost
    tally.settle(10.0)
    assert tally.counts() == {"sent": 3, "arrived": 2, "lost": 1, "right": 1, "middle": 0, "palm": 1, "taps": 1}
    assert [b for _, b in tally.done] == ["left", "right", "", "left"]


def test_a_click_noticed_before_its_press_is_read_still_matches():
    tally = tp.Tally()
    tally.click(5.00, "left")
    assert not tally.settle(5.3)                    # kept: its press may not have been read yet
    tally.press(press(4.95))
    tally.settle(5.4)
    assert tally.counts()["arrived"] == 1 and tally.counts()["taps"] == 0


def test_the_verdict_says_where_the_click_went():
    c = dict.fromkeys(tp.RESULT_KEYS, 0)
    assert tp.verdict(c)[0] == "muted"
    assert tp.verdict({**c, "taps": 2})[0] == "warn"
    assert tp.verdict({**c, "sent": 5, "arrived": 5})[0] == "good"
    tone, text = tp.verdict({**c, "sent": 5, "arrived": 3, "lost": 2, "palm": 1})
    assert tone == "bad" and "2 of 5" in text and "software" in text and "palm" in text
    tone, text = tp.verdict({**c, "sent": 5, "arrived": 5, "right": 1})
    assert tone == "warn" and "right or middle" in text


def test_the_report_has_the_pad_and_the_last_result(root, tmp_path, monkeypatch):
    monkeypatch.setenv("SC_STATE_DIR", str(tmp_path / "state"))
    put(root, "/proc/bus/input/devices", devices(("Microsoft Surface 045E:09AF Touchpad", FLAT)))
    text = tp.report_text()
    assert "does not report pressure" in text and "click test: not run" in text and "app: no" in text
    assert tp.save_result({"sent": 4, "arrived": "3", "lost": 1, "junk": 9})["arrived"] == 3
    put(root, "/etc/libinput/local-overrides.quirks", "# >>> Surface Companion: touchpad-pressure\n")
    text = tp.report_text()
    assert "sent 4, arrived 3, lost 1" in text and "app: yes" in text and "junk" not in text
    with pytest.raises(ValueError):
        tp.save_result({"sent": "many"})
