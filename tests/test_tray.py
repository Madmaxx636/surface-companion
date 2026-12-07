from surface_companion.ui import tray


ST = {"thermal": {"temps": [{"label": "CPU", "celsius": 51.2}, {"label": "GPU", "celsius": 60.0}], "fans": [{"rpm": 2400}]},
      "battery": {"present": True, "percent": 72}}


def test_tooltip_is_temperatures_and_fan_only():
    assert tray.tooltip(ST).splitlines() == ["Surface Companion", "CPU 51 °C · GPU 60 °C", "Fan 2400 RPM"]


def test_tooltip_with_nothing_known():
    assert tray.tooltip({}) == "Surface Companion"
