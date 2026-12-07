from surface_companion import ctl

ST = {"device": {"model": "Surface Book 2"},
      "thermal": {"temps": [{"label": "CPU", "celsius": 50.0, "crit": 100.0}], "fans": [{"label": "Fan", "rpm": 2000}]},
      "performance": {"available": True, "current": "balanced", "choices": [{"id": "balanced", "label": "Balanced"}]},
      "overrides": {"profile": "balanced"}, "display": {"keyboard": {"value": 2, "max": 3}},
      "book": {"dtx": True, "mode": "laptop"}}


def test_summary_for_the_widget():
    s = ctl.summary(ST)
    assert s["model"] == "Surface Book 2" and s["mode"] == "balanced"
    assert [m["id"] for m in s["modes"]] == ["system", "balanced"]
    assert s["keyboard"] == {"value": 2, "max": 3} and s["book"]["dtx"] and s["fans"][0]["rpm"] == 2000


def test_summary_when_the_device_has_no_modes_or_backlight():
    s = ctl.summary({"thermal": {"temps": [], "fans": []}, "performance": {"available": False}})
    assert s["modes"] == [] and s["mode"] is None and s["keyboard"] is None and not s["book"]["dtx"]


def test_system_mode_when_not_overridden_and_none_when_automatic():
    base = {**ST, "overrides": {}}
    assert ctl.summary(base)["mode"] == "system"
    assert ctl.summary({**ST, "overrides": {"auto_profile": True}})["mode"] is None
