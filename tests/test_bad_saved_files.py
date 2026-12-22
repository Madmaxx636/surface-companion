"""A saved file or preference that is valid to read but holds the wrong things (a damaged disk, a hand edit, another
version) is ignored. It must never stop the service or the window from starting."""
import json
import urllib.error

import pytest

from surface_companion import actions, automation, changelog, errorlog, gpuapps, records, steamgames, updates
from surface_companion.hw import sleeptest, throttle
from surface_companion.ui import guided, prefs, welcome

WRONG = ["null", "5", '"text"', "[1, 2]", "{", ""]


@pytest.fixture
def saved(monkeypatch):
    store = {}
    monkeypatch.setattr(prefs, "get", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(prefs, "put", lambda k, v: store.__setitem__(k, v))
    return store


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value))


@pytest.mark.parametrize("text", WRONG)
def test_settings_that_are_not_an_object_are_empty(tmp_path, text):
    write(tmp_path / "s.json", text)
    s = actions.Settings(path=tmp_path / "s.json")
    assert s.data == {} and s.overrides()["profile"] is False


def test_settings_with_wrong_values_are_ignored_at_start_up(tmp_path, root):
    write(tmp_path / "s.json", {"auto_profile": "yes", "kbd_timeout": "soon", "power_modes": 3})
    s = actions.Settings(path=tmp_path / "s.json")
    auto, kbd = automation.AutoProfile(s, ac_fn=lambda: True), automation.KbdTimeout(s, activity=None)
    auto.tick()
    assert auto.config() is None and kbd.seconds() is None and s.overrides()["kbd_timeout"] is None


@pytest.mark.parametrize("text", WRONG + [json.dumps({"parts": 3, "result": {"errors": "x"}, "running": {"text": 1},
                                                      "last_run": "never", "channel": "nightly"})])
def test_update_state_falls_back_to_its_defaults(text):
    write(updates.state_path(), text)
    s = updates.load()
    assert s["parts"]["app"] is True and s["result"] is None and s["running"] is None
    assert s["last_run"] == 0 and s["channel"] == "stable"


def test_bug_log_skips_entries_it_cannot_show():
    good = {"t": 1700000000, "source": "a", "message": "kept"}
    odd = [{"t": "yesterday"}, {"t": [1]}, {"t": 1e40}, {"t": 1700000001, "source": 3, "message": None, "trace": 5}]
    write(errorlog.path(), "\n".join([json.dumps(e) for e in [good, *odd]] + ["[1]", "{"]) + "\n")
    text = errorlog.render(errorlog.entries())
    assert "kept" in text and len(errorlog.entries()) == 2


@pytest.mark.parametrize("record", [{}, {"boot": 5}, {"boot": "a"}, {"boot": "a", "t": "x"}, {"boot": "a", "state": []},
                                    {"boot": "a", "t": 1, "seconds": "30", "boottime": 1, "monotonic": 1}])
def test_a_damaged_sleep_test_record_reads_as_not_run(root, record):
    records.save(sleeptest.RECORD, record)
    assert sleeptest.result()["state"] == "none"


def test_thermal_limits_ignore_a_damaged_record():
    write(throttle.state_path(), {"ac": "max", "battery": {"preset": "custom", "pl1": "lots"}, "factory": {"offset": 1},
                                  "perf_cap": "half"})
    s = throttle.load()
    assert s["ac"] == s["battery"] == {"preset": "default"} and s["factory"] is None and "perf_cap" not in s
    write(throttle.state_path(), "null")
    assert throttle.load()["factory"] is None


@pytest.mark.parametrize("text", WRONG)
def test_per_person_files(root, text):
    write(gpuapps._config(), text)
    write(steamgames._state_file(), text)
    assert gpuapps.settings() == {"automatic": True, "apps": {}}
    assert steamgames._state() == {"managed": [], "declined": []}


def test_a_damaged_kernel_history_cache_is_fetched_again(tmp_path):
    write(tmp_path / "c.json", [1])

    def offline(*a, **k):
        raise OSError("offline")
    with pytest.raises(OSError):
        changelog.kernel_history(opener=offline, cache=tmp_path / "c.json")


def test_first_start_preferences_can_hold_anything(saved, root):
    for resume in ('{"steps": 1}', "[]", "{"):
        saved[welcome.RESUME_PREF] = resume
        assert welcome.load_resume() is None
    saved[welcome.RESUME_PREF] = json.dumps({"boot": 3, "tries": "two", "steps": [
        None, {"id": "a"}, {"id": "b", "title": "B", "action": "apply_fix", "status": "done", "args": 4},
        {"id": "c", "title": "C", "action": "apply_fix", "status": "needs_you", "msg": 7}]})
    got = welcome.load_resume()
    assert got["tries"] == 0 and [s["id"] for s in got["steps"]] == ["c"]
    assert got["steps"][0]["args"] == {} and got["steps"][0]["msg"] == "7"
    for later in ('{"n": "many"}', '{"n": [1]}', "7", "{"):
        saved[welcome.LATER_PREF] = later
        assert welcome.snoozed() is False


def test_guided_answers_can_hold_anything(saved):
    for text in ("7", '{"Surface Go": 2}', '{"Surface Go": [true]}', "{"):
        saved[guided.PREF] = text
        assert guided.load_answers("Surface Go") == {}
        guided.save_answer("Surface Go", "screen", True)
        assert guided.load_answers("Surface Go") == {"screen": True}


def test_a_network_error_is_told_in_words_a_notification_can_show(monkeypatch):
    error = urllib.error.URLError("[Errno -3] Temporary failure in name resolution")
    assert str(error).startswith("<")                  # which notifications hide, leaving only "app:"
    why = updates._why(error)
    assert "<" not in why and "name resolution" in why and why.startswith("couldn't reach the download server")
    assert updates._why(TimeoutError()) == "TimeoutError"


def test_notification_text_keeps_what_looks_like_markup():
    from surface_companion.ui.main import MainWindow
    shown = []
    win = type("W", (), {"toast": lambda self, text: shown.append(text)})()
    MainWindow.notify(win, "An update failed", "app: <urlopen error nope>")
    assert shown == ["An update failed: app: ‹urlopen error nope›"]


def test_a_stray_byte_in_command_output_is_replaced_not_fatal():
    import sys

    from surface_companion import sysfs
    r = sysfs.run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok \\xe1\\xff line')"])
    assert r.returncode == 0 and r.stdout.startswith("ok ") and r.stdout.endswith(" line")


def test_one_broken_probe_does_not_lose_the_report(root, monkeypatch):
    from surface_companion import diag
    from surface_companion.hw import sleep
    from surface_companion.pkg import distro

    def broken():
        raise RuntimeError("probe fell over")
    monkeypatch.setattr(sleep, "report", broken)
    text = diag.collect(actions.device.detect(), distro.detect(), results={})
    assert "this part could not be collected: RuntimeError: probe fell over" in text
    assert "WHAT THE APP CHANGED RECENTLY" in text


@pytest.mark.parametrize("name", ["dev", "usb", "run", "sys"])
def test_a_name_that_is_also_a_folder_leaves_system_paths_alone(monkeypatch, name):
    monkeypatch.setattr(errorlog, "_names", lambda: [name])
    path = f"/{name}/thing0"
    text = errorlog.scrub(f"{path} opened by {name} (uid 1000), USER={name}, /home/{name}/x, run-media-{name}-STICK.mount")
    assert text.startswith(path + " opened by USER (uid 1000), USER=USER, /home/USER/x, ")
    assert f"-{name}-STICK" not in text


@pytest.mark.parametrize("line", ["usb 1-1: SerialNumber: 0123ABC", "serial number=0123ABC", "Serial: 0123ABC",
                                  "battery serial_number 0123ABC"])
def test_serial_numbers_are_left_out_of_the_report(line):
    from surface_companion import diag
    assert "0123ABC" not in diag._scrub(line)
