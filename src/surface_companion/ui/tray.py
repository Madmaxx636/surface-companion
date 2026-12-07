"""The tray icon's hover text and its click-open quick panel."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QVBoxLayout

from .widgets import Sparkline, SliderRow, button, label, separator


def tooltip(st: dict) -> str:
    """Temperatures and fan speed, one item per line."""
    lines = ["Surface Companion"]
    th = st.get("thermal") or {}
    temps = " · ".join(f"{t['label']} {t['celsius']:.0f} °C" for t in th.get("temps", [])[:3])
    if temps:
        lines.append(temps)
    fans = th.get("fans") or []
    if fans:
        lines.append(f"Fan {fans[0]['rpm']} RPM")
    return "\n".join(lines)


class TrayPopup(QFrame):
    """A small panel that opens beside the tray icon: readings, performance mode, brightness, and a way in."""

    def __init__(self, win):
        super().__init__(None, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.win = win
        self.setObjectName("trayPopup")
        self.setMinimumWidth(300)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        self.title = label("Surface Companion", "h2")
        self.readout = label("", "muted")
        lay.addWidget(self.title)
        lay.addWidget(self.readout)
        lay.addWidget(separator())
        lay.addWidget(label("Performance mode", "muted"))
        self.modes = QHBoxLayout()
        lay.addLayout(self.modes)
        self._mode_ids: tuple = ()
        self.mode_buttons: dict[str, object] = {}
        self.kbd_label = label("Keyboard backlight", "muted")
        self.kbd = SliderRow(0, 3, "")
        self.kbd.committed.connect(lambda v: self.win.backend.call(
            "set_keyboard", {"level": v}, ok=lambda _: self.win.refresh(), err=self.win.toast))
        lay.addWidget(self.kbd_label)
        lay.addWidget(self.kbd)
        self.spark_label = label("Temperature, last few minutes", "muted")
        self.spark = Sparkline(12, "accent", 40)
        lay.addWidget(self.spark_label)
        lay.addWidget(self.spark)
        self.detach_btn = button("Detach screen...", on_click=self._detach)
        lay.addWidget(self.detach_btn)
        lay.addWidget(separator())
        row = QHBoxLayout()
        row.addWidget(button("Open Surface Companion", "primary", self._open))
        row.addWidget(button("Quit", on_click=self.win.close_for_real))
        lay.addLayout(row)

    def _open(self):
        self.hide()
        self.win.showNormal()
        self.win.activateWindow()

    def _detach(self):
        """The Book page asks which programs use the GPU and confirms before anything happens."""
        self.hide()
        self.win.showNormal()
        self.win.activateWindow()
        self.win.goto("book")
        self.win.pages["book"].detach()

    def _pick(self, cid: str):
        self.win.backend.call("set_profile", {"profile": cid}, ok=lambda _: self.win.refresh(), err=self.win.toast)

    def update_state(self, st: dict):
        self.readout.setText("\n".join(tooltip(st).splitlines()[1:]) or "No readings yet")
        perf = st.get("performance") or {}
        choices = perf.get("choices", []) if perf.get("available") else []
        ids = tuple(c["id"] for c in choices)
        if ids != self._mode_ids:
            self._mode_ids = ids
            while self.modes.count():
                w = self.modes.takeAt(0).widget()
                if w:
                    w.deleteLater()
            self.mode_buttons = {}
            for c in choices:
                btn = button(c["label"], on_click=lambda _=False, cid=c["id"]: self._pick(cid))
                btn.setCheckable(True)
                self.modes.addWidget(btn)
                self.mode_buttons[c["id"]] = btn
        ovs = st.get("overrides") or {}
        for cid, btn in self.mode_buttons.items():
            btn.setChecked(not ovs.get("auto_profile") and ovs.get("profile") is not None and cid == perf.get("current"))
        kb = (st.get("display") or {}).get("keyboard")
        self.kbd_label.setVisible(bool(kb))
        self.kbd.setVisible(bool(kb))
        if kb:
            self.kbd.slider.setRange(0, max(1, kb.get("max") or 3))
            self.kbd.set_value(kb.get("value") or 0)
        bk = st.get("book") or {}
        self.detach_btn.setVisible(bool(bk.get("dtx")))
        self.detach_btn.setEnabled(bk.get("mode") != "tablet")
        temps = (st.get("thermal") or {}).get("temps") or []
        hist = self.win.history.get("t:" + temps[0]["label"], ()) if temps else ()
        self.spark_label.setText(f"{temps[0]['label']} temperature, last few minutes" if temps else "")
        self.spark_label.setVisible(bool(temps))
        self.spark.setVisible(bool(temps))
        self.spark.set_values(hist)

    def show_near(self, anchor):
        """Open next to the tray icon, kept on screen. `anchor` is the icon's rectangle (may be empty)."""
        self.adjustSize()
        screen = QApplication.screenAt(anchor.center()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        x = anchor.center().x() - self.width() // 2 if not anchor.isNull() else area.right() - self.width() - 12
        y = anchor.top() - self.height() - 8 if anchor.top() > area.center().y() else anchor.bottom() + 8
        if anchor.isNull():
            y = area.bottom() - self.height() - 12
        x = max(area.left() + 8, min(x, area.right() - self.width() - 8))
        y = max(area.top() + 8, min(y, area.bottom() - self.height() - 8))
        self.move(x, y)
        self.show()
