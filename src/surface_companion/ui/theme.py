"""One look on every desktop: Fusion style + our own palette and stylesheet.

Follows the system light/dark preference (Qt 6.5+ reads it from the desktop portal / platform
theme on GNOME, KDE, XFCE, etc.) and the accent colour chosen in the desktop's settings. Fonts are left alone so
text matches the rest of the desktop.
"""
from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import QObject, QPointF, QStandardPaths, Qt, pyqtSlot
from PyQt6.QtDBus import QDBusConnection, QDBusMessage
from PyQt6.QtGui import QColor, QImage, QPainter, QPalette, QPolygonF
from PyQt6.QtWidgets import QApplication

PORTAL = ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.portal.Settings")
APPEARANCE = "org.freedesktop.appearance"

LIGHT = dict(bg="#f3f4f6", surface="#ffffff", border="#dcdfe4", text="#1b1d21", muted="#5d6470",
             accent="#0f6cbd", accent_text="#ffffff", link="#0f6cbd", sidebar="#e9ebef", hover="#e1e5eb",
             good="#16794a", warn="#a15c00", bad="#b3261e", track="#cfd4db")
DARK = dict(bg="#1c1e22", surface="#262930", border="#383c45", text="#eceef2", muted="#a0a7b3",
            accent="#4aa3ff", accent_text="#06121f", link="#4aa3ff", sidebar="#17191c", hover="#30343d",
            good="#4cc38a", warn="#e5a542", bad="#ff7b72", track="#444955")

_current = LIGHT


def colors() -> dict:
    return _current


def is_dark(app: QApplication) -> bool:
    forced = os.environ.get("SC_THEME")
    if forced in ("dark", "light"):
        return forced == "dark"
    hints = app.styleHints()
    if hasattr(hints, "colorScheme"):                       # Qt 6.5+
        return hints.colorScheme() == Qt.ColorScheme.Dark
    return app.palette().color(QPalette.ColorRole.Window).lightness() < 128   # older Qt: infer from the palette


def system_accent() -> QColor | None:
    """The accent colour picked in the desktop's settings (Plasma, GNOME 47 and newer), from the settings portal.
    SC_ACCENT overrides it, and an empty one keeps the app's own blue."""
    forced = os.environ.get("SC_ACCENT")
    if forced is not None:
        return QColor(forced) if forced else None
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        for method in ("ReadOne", "Read"):                  # older portals only have Read
            try:
                reply = bus.call_sync(*PORTAL, method, GLib.Variant("(ss)", (APPEARANCE, "accent-color")),
                                      GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 500, None)
            except GLib.Error:
                continue
            red, green, blue = reply.unpack()[0]
            if all(0 <= v <= 1 for v in (red, green, blue)):       # out of range means "no preference"
                return QColor.fromRgbF(red, green, blue)
            break
    except Exception:  # noqa: BLE001 - no portal, no gi: the app's own colour is fine
        pass
    return None


def contrast(a: QColor, b: QColor) -> float:
    """WCAG contrast ratio, 1 (none) to 21 (black on white)."""
    def light(c: QColor) -> float:
        parts = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in (c.redF(), c.greenF(), c.blueF())]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
    high, low = sorted((light(a), light(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def with_accent(base: dict, accent: QColor) -> dict:
    """`base` with the desktop's accent: white text on it unless it is too light for that (as Plasma and GNOME do),
    and a shade of it that reads as text on the app's cards."""
    out = dict(base)
    out["accent"] = accent.name()
    out["accent_text"] = "#ffffff" if contrast(accent, QColor("#ffffff")) >= 2.2 else "#16181c"
    surface, toward = QColor(base["surface"]), QColor(base["text"])
    link = QColor(accent)
    for step in range(1, 11):
        if contrast(link, surface) >= 4.5:
            break
        t = step / 10
        link = QColor.fromRgbF(*(a * (1 - t) + b * t for a, b in zip((accent.redF(), accent.greenF(), accent.blueF()),
                                                                      (toward.redF(), toward.greenF(), toward.blueF()))))
    out["link"] = link.name()
    return out


class AccentWatcher(QObject):
    """Calls `changed` when another accent colour is picked while the app is open."""

    def __init__(self, changed, parent=None):
        super().__init__(parent)
        self.changed = changed
        QDBusConnection.sessionBus().connect(*PORTAL, "SettingChanged", self.setting)

    @pyqtSlot(QDBusMessage)
    def setting(self, message: QDBusMessage) -> None:
        args = message.arguments()
        if len(args) >= 2 and args[0] == APPEARANCE and args[1] == "accent-color":
            self.changed()


def down_arrow(color: str) -> str:
    """The arrow on drop-down lists. A style sheet can only take it from a file, so it is drawn once into the cache."""
    folder = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericCacheLocation)) / "surface-companion"
    path = folder / f"arrow-{color.lstrip('#')}.png"
    if not path.exists():
        image = QImage(20, 12, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawPolygon(QPolygonF([QPointF(1, 2), QPointF(19, 2), QPointF(10, 11)]))
        painter.end()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return ""
        image.save(str(path))
    return path.as_posix()


def apply(app: QApplication) -> None:
    global _current
    _current = DARK if is_dark(app) else LIGHT
    accent = system_accent()
    if accent is not None and accent.isValid():
        _current = with_accent(_current, accent)
    c = _current
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(c["bg"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(c["surface"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(c["bg"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(c["surface"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(c["accent"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(c["accent_text"]))
    pal.setColor(QPalette.ColorRole.Link, QColor(c["link"]))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(c["surface"]))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(c["muted"]))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet(c))


def stylesheet(c: dict) -> str:
    return f"""
    QMainWindow, QWidget#page {{ background: {c['bg']}; }}
    QScrollArea {{ border: none; background: transparent; }}
    QScrollArea > QWidget > QWidget {{ background: transparent; }}
    QLabel {{ background: transparent; }}
    QLabel#h1 {{ font-size: 22pt; font-weight: 600; }}
    QLabel#h2 {{ font-size: 12pt; font-weight: 600; }}
    QLabel#muted {{ color: {c['muted']}; }}
    QLabel#big {{ font-size: 26pt; font-weight: 600; }}

    QFrame#sidebar {{ background: {c['sidebar']}; border: none; }}
    QPushButton#nav {{ text-align: left; padding: 9px 12px; border: none; border-radius: 8px;
                       background: transparent; color: {c['text']}; }}
    QTabBar#sections::tab {{ padding: 7px 14px; margin-right: 4px; border: none; border-radius: 8px; background: transparent; }}
    QTabBar#sections::tab:hover {{ background: {c['hover']}; }}
    QTabBar#sections::tab:selected {{ background: {c['accent']}; color: {c['accent_text']}; }}
    QPushButton#nav:hover {{ background: {c['hover']}; }}
    QPushButton#nav:checked {{ background: {c['accent']}; color: {c['accent_text']}; }}

    QFrame#card {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 12px; }}
    QFrame#card QLabel {{ background: transparent; }}
    QFrame#banner {{ border-radius: 10px; border: 1px solid {c['border']}; background: {c['surface']}; }}
    QFrame#sep {{ background: {c['border']}; max-height: 1px; min-height: 1px; border: none; }}

    QPushButton {{ padding: 7px 16px; border-radius: 8px; border: 1px solid {c['border']};
                   background: {c['surface']}; color: {c['text']}; }}
    QPushButton:hover {{ background: {c['hover']}; }}
    QPushButton:disabled {{ color: {c['muted']}; }}
    QPushButton#primary {{ background: {c['accent']}; color: {c['accent_text']}; border: 1px solid {c['accent']}; }}
    QPushButton#primary:hover {{ background: {c['accent']}; opacity: 0.9; }}
    QPushButton#primary:disabled {{ background: {c['track']}; border-color: {c['track']}; color: {c['muted']}; }}
    QPushButton#segl, QPushButton#segr {{ padding: 6px 10px; border: 1px solid {c['border']}; background: {c['surface']}; }}
    QPushButton#segl {{ border-top-right-radius: 0; border-bottom-right-radius: 0; }}
    QPushButton#segr {{ border-top-left-radius: 0; border-bottom-left-radius: 0; border-left: none; }}
    QPushButton#segl:checked, QPushButton#segr:checked {{ background: {c['accent']}; color: {c['accent_text']}; border-color: {c['accent']}; }}
    QPushButton#link {{ border: none; background: transparent; color: {c['link']}; text-align: left; padding: 4px 6px; }}
    QPushButton#link:hover {{ text-decoration: underline; background: transparent; }}
    QPushButton[tour="true"] {{ border: 2px solid {c['accent']}; }}
    QFrame#tourcard {{ background: {c['surface']}; border: 2px solid {c['accent']}; border-radius: 12px; }}
    QFrame#tourcard QLabel {{ background: transparent; }}
    QPushButton#dangerfill {{ background: {c['bad']}; color: #ffffff; border: 1px solid {c['bad']}; font-weight: 600; }}
    QPushButton#dangerfill:disabled {{ background: {c['track']}; border-color: {c['track']}; color: {c['muted']}; }}
    QFrame#riskhead {{ background: {c['bad']}; border-radius: 10px; }}
    QFrame#riskhead QLabel {{ color: #ffffff; background: transparent; }}
    QFrame#riskbox {{ border: 2px solid {c['bad']}; border-radius: 10px; background: {c['surface']}; }}
    QFrame#riskbox QLabel {{ background: transparent; }}
    QCheckBox {{ spacing: 8px; }}
    QPushButton#danger {{ color: {c['bad']}; }}
    QPushButton#choice {{ text-align: left; padding: 12px 14px; border-radius: 10px; }}
    QPushButton#choice:checked {{ border: 2px solid {c['accent']}; background: {c['surface']}; }}

    QSlider::groove:horizontal {{ height: 6px; border-radius: 3px; background: {c['track']}; }}
    QSlider::sub-page:horizontal {{ background: {c['accent']}; border-radius: 3px; }}
    QSlider::handle:horizontal {{ background: {c['surface']}; border: 2px solid {c['accent']};
                                  width: 16px; height: 16px; margin: -7px 0; border-radius: 9px; }}
    QSlider::handle:horizontal:hover {{ background: {c['hover']}; }}

    QComboBox, QLineEdit {{ padding: 6px 10px; border-radius: 8px; border: 1px solid {c['border']};
                            background: {c['surface']}; }}
    QLineEdit:focus, QComboBox:focus {{ border-color: {c['accent']}; }}
    QSpinBox QLineEdit {{ padding: 0; border: none; }}
    QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right; width: 22px; border: none; }}
    QComboBox::down-arrow {{ image: url("{down_arrow(c['muted'])}"); width: 10px; height: 6px; }}
    QComboBox QAbstractItemView {{ background: {c['surface']}; selection-background-color: {c['accent']};
                                   selection-color: {c['accent_text']}; border: 1px solid {c['border']}; }}
    QPlainTextEdit {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 8px;
                      font-family: monospace; padding: 6px; }}
    QScrollBar:vertical {{ width: 10px; background: transparent; }}
    QScrollBar::handle:vertical {{ background: {c['track']}; border-radius: 5px; min-height: 30px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
    QToolTip {{ background: {c['surface']}; color: {c['text']}; border: 1px solid {c['border']}; padding: 4px; }}
    """
