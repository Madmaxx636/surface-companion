import pytest
from PyQt6.QtGui import QColor

from surface_companion.ui import theme

# Plasma's blue, GNOME's blue and green, a very light yellow, a very dark blue, black and white
ACCENTS = ["#3daee9", "#3584e4", "#26a269", "#f5c211", "#0b1d51", "#000000", "#ffffff"]


@pytest.mark.parametrize("base", [theme.LIGHT, theme.DARK], ids=["light", "dark"])
@pytest.mark.parametrize("accent", ACCENTS)
def test_any_accent_the_desktop_offers_stays_readable(base, accent):
    colors = theme.with_accent(base, QColor(accent))
    assert colors["accent"] == accent
    assert theme.contrast(QColor(colors["link"]), QColor(base["surface"])) >= 4.5      # as text on a card
    assert theme.contrast(QColor(colors["accent_text"]), QColor(accent)) >= 2.2        # text on the accent


def test_white_on_the_usual_blues_and_dark_on_light_accents():
    assert theme.with_accent(theme.LIGHT, QColor("#3daee9"))["accent_text"] == "#ffffff"
    assert theme.with_accent(theme.LIGHT, QColor("#f5c211"))["accent_text"] == "#16181c"


def test_the_accent_can_be_set_or_left_alone(monkeypatch):
    monkeypatch.setenv("SC_ACCENT", "#26a269")
    assert theme.system_accent().name() == "#26a269"
    monkeypatch.setenv("SC_ACCENT", "")
    assert theme.system_accent() is None


def test_only_a_change_of_accent_restyles_the_window():
    class Message:
        def __init__(self, *args):
            self.args = list(args)

        def arguments(self):
            return self.args
    hits = []
    watcher = theme.AccentWatcher(lambda: hits.append(1))
    watcher.setting(Message("org.freedesktop.appearance", "color-scheme", 1))
    watcher.setting(Message("org.gnome.desktop.interface", "accent-color", "teal"))
    assert not hits
    watcher.setting(Message("org.freedesktop.appearance", "accent-color", (0.1, 0.5, 0.3)))
    assert hits == [1]
