"""The timed sleep test: the alarm is set, the computer suspends the ordinary way, and what happened is worked out
afterwards, including a wake that never came."""
from subprocess import CompletedProcess

import pytest

from surface_companion import records, sysfs
from surface_companion.hw import sleeptest

from conftest import put


@pytest.fixture
def box(root, monkeypatch, tmp_path):
    put(root, "/sys/class/rtc/rtc0/wakealarm", "")
    put(root, "/sys/class/rtc/rtc0/since_epoch", "1000")
    put(root, "/proc/sys/kernel/random/boot_id", "aaaa-bbbb")
    clock = [500.0, 500.0]                                      # with sleep, without
    monkeypatch.setattr(sleeptest, "_clocks", lambda: tuple(clock))
    ran, journal = [], []

    def run(argv, **kw):
        ran.append(argv)
        out = "\n".join(journal) if argv[0] == "journalctl" else ""
        return CompletedProcess(argv, 0, out, "")
    monkeypatch.setattr(sysfs, "run", run)
    return root, clock, ran, journal


def alarm(root):
    return (root / "sys/class/rtc/rtc0/wakealarm").read_text()


def asleep(clock, slept, awake=3.0):
    clock[0] += slept + awake
    clock[1] += awake


def test_start_sets_the_alarm_writes_a_note_and_suspends(box):
    root, _, ran, _ = box
    assert sleeptest.result()["state"] == "none"
    sleeptest.start(30)
    assert alarm(root) == "1030" and ["systemctl", "suspend"] in ran
    assert records.load(sleeptest.RECORD)["boot"] == "aaaa-bbbb"
    assert sleeptest.result()["state"] == "running"


@pytest.mark.parametrize("slept, state", [(27, "passed"), (3, "early"), (200, "late")])
def test_how_long_it_slept_decides(box, slept, state):
    root, clock, _, _ = box
    sleeptest.start(30)
    asleep(clock, slept)
    res = sleeptest.result()
    assert res["state"] == state and alarm(root) == "0"
    assert sleeptest.result()["state"] == state                  # decided once, and remembered


def test_never_going_to_sleep(box):
    _, clock, _, _ = box
    sleeptest.start(30)
    asleep(clock, 0, awake=60)
    assert sleeptest.result()["state"] == "no-sleep"


def test_kernel_errors_around_the_sleep_are_reported(box):
    _, clock, _, journal = box
    sleeptest.start(30)
    asleep(clock, 27)
    journal += ["[1.0] PM: suspend entry (s2idle)", "[2.0] PM: Some devices failed to suspend, or early wake",
                "[3.0] usb 1-1: error -71"]
    res = sleeptest.result()
    assert res["state"] == "errors" and res["log"] == ["[2.0] PM: Some devices failed to suspend, or early wake"]


def test_a_wake_that_never_came_is_noticed_at_the_next_start(box):
    root, _, ran, journal = box
    sleeptest.start(30)
    put(root, "/proc/sys/kernel/random/boot_id", "cccc-dddd")     # switched off by hand and started again
    journal.append("[9.0] PM: suspend entry (s2idle)")
    res = sleeptest.result()
    assert res["state"] == "no-wake" and res["log"] == ["[9.0] PM: suspend entry (s2idle)"]
    assert any(a[0] == "journalctl" and "aaaabbbb" in a for a in ran)      # the log of the start-up that failed


def test_a_refused_suspend_is_recorded(box, monkeypatch):
    root, _, _, _ = box
    monkeypatch.setattr(sysfs, "run", lambda argv, **kw: CompletedProcess(argv, 1, "", "Operation inhibited"))
    with pytest.raises(RuntimeError, match="inhibited"):
        sleeptest.start(30)
    assert sleeptest.result()["state"] == "no-sleep" and alarm(root) == "0"


def test_a_clock_that_cannot_wake_says_so(root):
    assert "can't wake it" in sleeptest.unavailable()
    with pytest.raises(RuntimeError):
        sleeptest.start()


def test_the_health_check_reports_the_last_test(box, monkeypatch):
    from surface_companion import systemtest
    from surface_companion.hw import sleep
    monkeypatch.setattr(sleep, "state", lambda: {"mem_sleep": {"modes": ["s2idle"], "current": "s2idle"},
                                                  "s0ix_residency_us": 5})
    _, clock, _, _ = box
    assert systemtest.c_sleep(None)["status"] == "ok"
    sleeptest.start(30)
    asleep(clock, 200)
    res = systemtest.c_sleep(None)
    assert res["status"] == "warn" and "timer did not wake it" in res["detail"]
