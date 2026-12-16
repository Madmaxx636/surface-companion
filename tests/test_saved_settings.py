from conftest import put

from surface_companion import actions
from surface_companion.hw import perf

PROFILE = "/sys/firmware/acpi/platform_profile"


def settings(root, **data):
    s = actions.Settings(path=root / "settings.json")
    s.data = dict(data)
    return s


def test_missing_driver_is_not_an_error_and_is_said_once(root, capsys):
    s = settings(root, profile="low-power")
    assert s.reapply() == [] and s.reapply() == []
    assert capsys.readouterr().err.count("is waiting") == 1
    assert s.data["profile"] == "low-power"                      # kept for when the driver is back


def test_setting_already_in_place_is_not_written_again(root, monkeypatch):
    put(root, PROFILE, "low-power")
    put(root, PROFILE + "_choices", "low-power balanced performance")
    monkeypatch.setattr(perf, "set_profile", lambda p: (_ for _ in ()).throw(AssertionError("written")))
    assert settings(root, profile="low-power").reapply() == []


def test_changed_setting_is_put_back(root):
    f = put(root, PROFILE, "balanced")
    put(root, PROFILE + "_choices", "low-power balanced")
    assert settings(root, profile="low-power").reapply() == []
    assert f.read_text() == "low-power"


def test_blacklist_is_named(root):
    put(root, "/etc/modprobe.d/x.conf", "# a comment\nblacklist surface_platform_profile\n")
    assert perf.state() == {"available": False, "blocked_by": "/etc/modprobe.d/x.conf"}
