"""The tray icon's hover text and its menu.

Both are the desktop's own: the tooltip is shown by the panel and the menu is exported over D-Bus and drawn by it, so
they look like every other tray icon. (A custom popup window isn't possible there: Wayland won't place a window
beside a tray icon.)
"""
from __future__ import annotations

from PyQt6.QtGui import QAction, QActionGroup
from PyQt6.QtWidgets import QMenu

KEYBOARD_LEVELS = ["Off", "Low", "Medium", "High"]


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


class TrayMenu:
    """Readings, performance mode, keyboard backlight and, on a Surface Book, Detach. Updated in place so a menu
    that is open isn't rebuilt under the pointer."""

    def __init__(self, win):
        self.win = win
        self.menu = QMenu()
        self.temps = self._info()
        self.fan = self._info()
        self.menu.addSeparator()
        self.modes_title = self._info("Performance mode")
        self.mode_actions: dict[str, QAction] = {}
        self._mode_ids: tuple = ()
        self._after_modes = self.menu.addSeparator()
        self.kbd_menu = self.menu.addMenu("Keyboard backlight")
        self.kbd_group = QActionGroup(self.kbd_menu)
        self.kbd_actions: list[QAction] = []
        self._kbd_max = -1
        self.detach = self.menu.addAction("Detach screen…", self._detach)
        self.menu.addSeparator()
        self.menu.addAction("Open Surface Companion", self._open)
        self.menu.addAction("Quit", win.close_for_real)

    def _info(self, text: str = "") -> QAction:
        a = self.menu.addAction(text)
        a.setEnabled(False)
        return a

    def _open(self):
        self.win.showNormal()
        self.win.activateWindow()

    def _detach(self):
        """The Book page asks which programs use the GPU and confirms before anything happens."""
        self._open()
        self.win.goto("book")
        self.win.pages["book"].detach()

    def _call(self, action: str, args: dict):
        self.win.backend.call(action, args, ok=lambda _: self.win.refresh(), err=self.win.toast)

    def update_state(self, st: dict):
        th = st.get("thermal") or {}
        temps = " · ".join(f"{t['label']} {t['celsius']:.0f} °C" for t in th.get("temps", [])[:3])
        self.temps.setText(temps)
        self.temps.setVisible(bool(temps))
        fans = th.get("fans") or []
        self.fan.setText(f"Fan {fans[0]['rpm']} RPM" if fans else "")
        self.fan.setVisible(bool(fans))

        perf = st.get("performance") or {}
        choices = ([{"id": "system", "label": "System"}] + perf["choices"]) if perf.get("available") else []
        ids = tuple(c["id"] for c in choices)
        if ids != self._mode_ids:
            self._mode_ids = ids
            for a in self.mode_actions.values():
                self.menu.removeAction(a)
            self.mode_actions = {}
            for c in choices:
                a = QAction(c["label"], self.menu)
                a.setCheckable(True)
                a.triggered.connect(lambda _=False, cid=c["id"]: self._call("set_profile", {"profile": cid}))
                self.menu.insertAction(self._after_modes, a)
                self.mode_actions[c["id"]] = a
        self.modes_title.setVisible(bool(choices))
        ovs = st.get("overrides") or {}
        want = None if ovs.get("auto_profile") else (perf.get("current") if ovs.get("profile") else "system")
        for cid, a in self.mode_actions.items():
            a.setChecked(cid == want)

        kb = (st.get("display") or {}).get("keyboard")
        self.kbd_menu.menuAction().setVisible(bool(kb))
        if kb:
            top = max(1, kb.get("max") or 3)
            if top != self._kbd_max:
                self._kbd_max = top
                for a in self.kbd_actions:
                    self.kbd_menu.removeAction(a)
                self.kbd_actions = []
                for lvl in range(top + 1):
                    a = QAction(KEYBOARD_LEVELS[lvl] if top == 3 and lvl < 4 else str(lvl), self.kbd_menu)
                    a.setCheckable(True)
                    a.setActionGroup(self.kbd_group)
                    a.triggered.connect(lambda _=False, v=lvl: self._call("set_keyboard", {"level": v}))
                    self.kbd_menu.addAction(a)
                    self.kbd_actions.append(a)
            cur = kb.get("value") or 0
            for lvl, a in enumerate(self.kbd_actions):
                a.setChecked(lvl == cur)

        bk = st.get("book") or {}
        self.detach.setVisible(bool(bk.get("dtx")))
        self.detach.setEnabled(bk.get("mode") != "tablet")
