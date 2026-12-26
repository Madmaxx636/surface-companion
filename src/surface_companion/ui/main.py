from __future__ import annotations

from collections import defaultdict, deque

from PyQt6.QtCore import QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (QMenu as _QMenu, QButtonGroup, QFrame, QHBoxLayout, QLabel, QMainWindow, QPushButton,
                             QStackedWidget, QTabBar, QSystemTrayIcon, QVBoxLayout, QWidget)

from . import desktopnotify, icons, prefs, theme
from .backend import Backend
from .. import errorlog, updates
from ..hw import inputswitch
import subprocess
import time

from ..pkg import community, nvidia as nvidia_mod
from .dialogs import JobDialog, confirm, confirm_risk, notify
from . import welcome
from .welcome import Tour, WelcomeWizard
from .tuning import TuningPage
from .pages import (BookPage, CameraPage, DisplayPage, FixesPage, MemoryPage, OverviewPage, PenPage, PerformancePage,
                    PowerPage, SoftwarePage, TestPage, AboutPage)
from .tray import TrayMenu, tooltip as tray_tooltip
from .widgets import label

AUTOFIX_POLL_MS = 5 * 60 * 1000

POLL_MS = 2500
HIDDEN_POLL_MS = 10_000
# the sidebar: related pages share one entry and appear as tabs
SECTIONS = (("Home", "home", ("overview",)), ("Performance", "performance", ("performance", "memory", "tuning")),
            ("Battery & Sleep", "sleep", ("sleep",)), ("Screen & Input", "display", ("display", "pen", "camera")),
            ("Surface Book", "book", ("book",)), ("Updates & Fixes", "fixes", ("software", "fixes")),
            ("System test", "test", ("test",)), ("About", "about", ("about",)))
TAB_NAMES = {"performance": "Power & heat", "memory": "Memory", "tuning": "Cores & graphics", "software": "Software", "fixes": "Fixes"}


class MainWindow(QMainWindow):
    error_seen = pyqtSignal(dict)

    def __init__(self, backend: Backend):
        super().__init__()
        self.backend = backend
        self.setup_open = False                 # the first-start window is showing
        self.state: dict | None = None
        self.software: dict | None = None
        self.updates: list = []
        self.history: dict[str, deque] = defaultdict(lambda: deque(maxlen=120))   # ~5 minutes of samples
        self.distro_name = ""
        self.advanced = bool(prefs.get("advanced", False))
        self.brightness_system = bool(prefs.get("brightness_system", False))
        self._reminded = False
        self._modal: list = []             # (widget, advanced_only, simple_only)
        self.setWindowTitle("Surface Companion")
        self.setWindowIcon(icons.app_icon())
        self.resize(1000, 700)
        self.setMinimumSize(760, 520)
        saved_size = prefs.get("window")
        if saved_size:
            try:
                self.restoreGeometry(saved_size)
            except TypeError:                       # a damaged setting; keep the usual size
                pass
        for keys, action in (("Ctrl+Q", self.close_for_real), ("Ctrl+W", self.close), ("F5", self.refresh)):
            QShortcut(QKeySequence(keys), self, activated=action)

        root = QWidget()
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(210)
        sl = QVBoxLayout(self.sidebar)
        sl.setContentsMargins(10, 14, 10, 12)
        sl.setSpacing(2)
        sl.addWidget(label("Surface Companion", "h2"))
        sl.addSpacing(10)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.stack = QStackedWidget()
        self.pages: dict[str, QWidget] = {}
        self.nav: dict[str, QPushButton] = {}
        classes = {c.key: c for c in (OverviewPage, DisplayPage, PerformancePage, MemoryPage, PowerPage, BookPage, PenPage,
                                      CameraPage, FixesPage, TuningPage, TestPage, SoftwarePage, AboutPage)}
        self.section_of: dict[str, tuple] = {}          # page key -> its section's page keys
        self.last_page: dict[tuple, str] = {}
        self.icon_names = {}
        for title, icon, keys in SECTIONS:
            b = QPushButton("  " + title.replace("&", "&&"))
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=keys: self.goto(self.last_page.get(k, k[0])))
            self.nav_group.addButton(b)
            sl.addWidget(b)
            for key in keys:
                page = classes[key](self)
                self.pages[key] = page
                self.stack.addWidget(page)
                self.section_of[key] = keys
                self.nav[key] = b                          # every page in a section shares its sidebar button
                self.icon_names[key] = icon
        self.nav["book"].setVisible(False)
        sl.addStretch(1)
        self.mode_box = QFrame()
        ml = QHBoxLayout(self.mode_box)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(0)
        self.simple_btn, self.adv_btn = QPushButton("Simple"), QPushButton("Advanced")
        self.mode_group = QButtonGroup(self)
        for b, name in ((self.simple_btn, "segl"), (self.adv_btn, "segr")):
            b.setObjectName(name)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.mode_group.addButton(b)
            ml.addWidget(b)
        self.simple_btn.setToolTip("Just the essentials")
        self.adv_btn.setToolTip("Everything: clock speeds, history graphs, all sensors, community drivers, extra fixes")
        self.simple_btn.clicked.connect(lambda: self.set_advanced(False))
        self.adv_btn.clicked.connect(lambda: self.set_advanced(True))
        sl.addWidget(self.mode_box)
        self.tour = Tour(self)
        self.help_btn = QPushButton("Setup and tour…")
        self.help_btn.setObjectName("link")
        self.help_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        help_menu = _QMenu(self.help_btn)
        help_menu.addAction("Run setup again", self.run_welcome)
        help_menu.addAction("Take the tour", self.start_tour)
        self.help_btn.clicked.connect(lambda: help_menu.exec(self.help_btn.mapToGlobal(self.help_btn.rect().topRight())))
        sl.addWidget(self.help_btn)
        self.status = QLabel("")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        sl.addWidget(self.status)
        outer.addWidget(self.sidebar)

        right = QVBoxLayout()
        right.setSpacing(0)
        outer.addLayout(right, 1)
        self.tabs = QTabBar()
        self.tabs.setObjectName("sections")
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        self.tabs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tabs.currentChanged.connect(lambda i: i >= 0 and self.goto(self.tabs.tabData(i)))
        self.tab_row = QWidget()
        row = QHBoxLayout(self.tab_row)
        row.setContentsMargins(28, 14, 28, 0)
        row.addWidget(self.tabs)
        row.addStretch(1)
        right.addWidget(self.tab_row)
        right.addWidget(self.stack, 1)
        self.toast_label = QLabel("")
        self.toast_label.setObjectName("banner")
        self.toast_label.setWordWrap(True)
        self.toast_label.setContentsMargins(16, 8, 16, 8)
        self.toast_label.hide()
        right.addWidget(self.toast_label)
        self.toast_timer = QTimer(self, singleShot=True, interval=7000)
        self.toast_timer.timeout.connect(self.toast_label.hide)

        self.inputs_off: list[dict] = []      # built-in keyboard or touchpad that KDE has switched off
        self._inputs_told, self._started = "", time.monotonic()
        self.nav_group.buttonToggled.connect(self._nav_icons)
        self.set_advanced(self.advanced, save=False)
        self.restyle()
        self.timer = QTimer(self, interval=POLL_MS)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.backend.daemonChanged.connect(lambda _: self.refresh())
        self.goto("overview")
        self.refresh()
        self.backend.call("get_software", ok=self._got_software, err=lambda m: None)
        self._tray()
        self.autofix_timer = QTimer(self, interval=AUTOFIX_POLL_MS)
        self.autofix_timer.timeout.connect(self.check_autofix)
        self.autofix_timer.start()
        self.updates_timer = QTimer(self, interval=60_000)
        self.updates_timer.timeout.connect(self.check_updates)
        self.updates_timer.timeout.connect(self.check_inputs)
        self.updates_timer.start()
        QTimer.singleShot(3_000, self.check_inputs)
        self._hot_since = self._hot_told = None
        # at login: ask the service to look, then report anything it installed
        QTimer.singleShot(20_000, lambda: self.backend.call("check_updates_on_login", ok=lambda _: None,
                                                            err=lambda m: None))

    # -- theming
    def restyle(self):
        c = theme.colors()
        for key, b in self.nav.items():
            b.setIcon(icons.icon(self.icon_names[key], c["text"]))
        self._nav_icons()

    def _nav_icons(self, *_):
        c = theme.colors()
        for key, b in self.nav.items():
            b.setIcon(icons.icon(self.icon_names[key], c["accent_text"] if b.isChecked() else c["text"]))

    # -- tray
    def _tray(self):
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(icons.tray_icon(), self)
        self.tray.setToolTip("Surface Companion")
        self.tray_ui = TrayMenu(self)
        self.tray.setContextMenu(self.tray_ui.menu)
        self.notifier = desktopnotify.Notifier(self.show_page, parent=self)
        self.tray.messageClicked.connect(lambda: self.show_page())      # where the fallback message is used
        self.tray.activated.connect(lambda r: self.showNormal() or self.activateWindow()
                                    if r == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.show()

    def _update_tray(self):
        if not self.tray or not self.state:
            return
        self.tray.setToolTip(tray_tooltip(self.state))
        self.tray_ui.update_state(self.state)

    def close_for_real(self):
        self.remember_size()
        self.tray = None
        from PyQt6.QtWidgets import QApplication
        QApplication.quit()

    def remember_size(self):
        prefs.put("window", self.saveGeometry())

    def closeEvent(self, e):
        self.remember_size()
        if getattr(self, "tray", None) and self.tray.isVisible():
            self.hide()      # keep running in the tray so profile switching stays one click away
            e.ignore()
        else:
            e.accept()

    # -- first run, setup and tour
    def tell_about_sleep_test(self):
        """A sleep test that never woke up is only noticed after the computer has been switched on again."""
        def got(r):
            when = str(r.get("t"))                               # stored preferences come back as text
            if r.get("state") == "no-wake" and prefs.get("sleeptest_told", "") != when:
                prefs.put("sleeptest_told", when)
                self.notify("The sleep test did not wake up",
                            "What the computer logged is in the report: System test, Full diagnostic report.")
        self.backend.call("sleep_test_result", ok=got, err=lambda m: None)

    def maybe_first_run(self):
        resume = welcome.load_resume()
        if resume:                                    # setup is waiting for a restart, and then carries on
            if resume.get("boot") == welcome.boot_id():
                return
            if resume.get("tries", 0) < welcome.MAX_ASKS:
                self.run_welcome(resume)
            else:                                     # enough: say so once instead of going quiet half set up
                welcome.save_resume(None)
                prefs.put("firstrun_done", True)
                self.notify("Setup isn't finished", "A step is still waiting for something at start-up. Run setup "
                            "again from the Help menu when you're ready.")
            return
        if not prefs.get("firstrun_done", False) and not welcome.snoozed():
            self.run_welcome()

    def run_welcome(self, resume=None):
        self.setup_open = True              # an update of the app waits until setup is closed before restarting it
        try:
            dlg = WelcomeWizard(self, resume=resume or None)     # a menu click passes False
            dlg.exec()
        finally:
            self.setup_open = False
        self.refresh()
        self.backend.call("get_software", ok=self._software_and_page, err=lambda m: None)
        if dlg.want_tour:
            QTimer.singleShot(300, self.start_tour)

    def start_tour(self):
        self.tour.start()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.tour.isVisible():
            self.tour.show_step(self.tour.i)

    def set_brightness_system(self, on: bool):
        """On: the app never writes screen brightness; the desktop and firmware own it."""
        self.brightness_system = on
        prefs.put("brightness_system", on)
        if self.state:
            self.stack.currentWidget().update_state(self.state)

    # -- automatic fixes
    def watch_gpu_apps(self):
        """Keep newly installed games on the NVIDIA GPU; does nothing on machines without one."""
        def sync():
            from .. import gpuapps, steamgs
            from ..hw import book
            if steamgs.enabled():
                steamgs.refresh()            # new games get the launch option once Steam is closed
            return gpuapps.sync() if book.dgpu() or steamgs.enabled() else 0
        self.backend.run_local(sync, ok=lambda _: None, err=lambda m: None)

    def start_autofix(self):
        """At login: apply this user's per-user fixes (follows the system-wide switch), then report what the service did."""
        def run_user():
            from .. import device as device_mod
            from ..fixes import auto
            from ..fixes.base import Ctx
            from ..pkg import distro as dist_mod
            from ..fixes import touchpad
            touchpad.restore()                         # 0.19.3's touchpad click change was removed; undo it once
            return auto.run_user(Ctx(device_mod.detect(), dist_mod.detect()), lambda line: None)
        self.backend.run_local(run_user, ok=lambda ev: self._report_autofix(ev or [], user=True), err=lambda m: None)
        self.check_autofix()

    def check_autofix(self):
        self.backend.call("get_autofix", ok=self._got_autofix, err=lambda m: None)

    def _got_autofix(self, s: dict):
        self.autofix = s
        hist = s.get("history", [])
        seen = int(prefs.get("autofix_seen", 0) or 0)
        if not seen:                                   # first look on this account: don't replay old history
            prefs.put("autofix_seen", max([int(time.time())] + [e["t"] for e in hist]))
            return
        new = [e for e in hist if e["t"] > seen]
        if new:
            prefs.put("autofix_seen", max(e["t"] for e in new))
            self._report_autofix(new)

    def _report_autofix(self, events: list[dict], user: bool = False):
        done = [e for e in events if e["event"] in ("applied", "repaired")]
        bad = [e for e in events if e["event"] in ("failed", "held")]
        if done:
            names = ", ".join(e["title"] for e in done[:3]) + (f" and {len(done) - 3} more" if len(done) > 3 else "")
            restart = any(e["msg"] == "Restart to finish." for e in done)
            self.notify("Fixes applied automatically" if not user else "Your fixes were applied",
                        names + (". Restart to finish." if restart else "."))
        wait = [e for e in events if e["event"] == "waiting"]
        if wait:
            self.notify("One step needs you", f"{wait[0]['title']}: {wait[0]['msg']}")
        if bad:
            self.notify("A fix could not be applied", f"{bad[0]['title']}: {bad[0]['msg']} See the Fixes page.")

    # -- a built-in keyboard or touchpad switched off in KDE
    def check_inputs(self):
        self.backend.run_local(inputswitch.switched_off, ok=self._got_inputs, err=lambda m: None)

    def _got_inputs(self, off: list | None):
        if off is None:                                 # not KDE, or KDE didn't answer: nothing learned
            return
        if off != self.inputs_off:
            self.inputs_off = off
            self.pages["overview"]._render_attention()
            self.pages["test"].inputs_changed()
        if not off:
            self._inputs_told = ""
            if prefs.get("inputs_left_off", ""):
                prefs.put("inputs_left_off", "")
            return
        key = "|".join(sorted({d["name"] for d in off}))
        # a touchpad switched off later on was most likely switched off on purpose, with its shortcut
        early = time.monotonic() - self._started < 150
        if key in (self._inputs_told, prefs.get("inputs_left_off", "")) or not (early or any(d["keyboard"] for d in off)):
            return
        self._inputs_told = key
        what = inputswitch.what(off)
        self.notify(f"Your Surface's {what} {'are' if ' and ' in what else 'is'} switched off",
                    "KDE is set to ignore it. It isn't broken.",
                    buttons=[("on", "Turn it on", self.turn_inputs_on),
                             ("leave", "Leave it off", lambda: prefs.put("inputs_left_off", key))])

    def turn_inputs_on(self):
        def done(left: list):
            self._got_inputs(left)
            if left:
                self.notify("Couldn't switch it on", "KDE didn't accept the change. The switch is the Enabled=false "
                            "line in ~/.config/kcminputrc.")
            else:
                self.toast("Switched on.")
        self.backend.run_local(inputswitch.turn_on, ok=done, err=lambda m: self.toast(f"Couldn't switch it on: {m}"))

    def check_updates(self):
        self.backend.call("get_updates", ok=self._got_updates, err=lambda m: None)

    def _got_updates(self, s: dict):
        r = s.get("result")
        if not r or r["t"] <= int(prefs.get("updates_seen", 0) or 0):
            return
        prefs.put("updates_seen", r["t"])
        told = updates.describe(r)
        if told:
            self.notify(*told)

    def _check_temperature(self, th: dict, now: float | None = None):
        """One notification when the CPU stays very hot for a minute; quiet for 15 minutes after."""
        now = time.monotonic() if now is None else now
        cpu = next((t["celsius"] for t in th.get("temps", []) if t["label"] == "CPU"), None)
        if cpu is None or cpu < 90 or not prefs.get("temp_alert", True):
            self._hot_since = None
            return
        self._hot_since = self._hot_since or now
        if now - self._hot_since >= 60 and (self._hot_told is None or now - self._hot_told >= 900):
            self._hot_told = now
            self.notify("Your Surface is running hot", f"The CPU has been at {cpu:.0f} °C for over a minute.")

    def listen_for_errors(self):
        """Tell the person once when a new kind of error is recorded, from whichever thread it happened on."""
        self._error_told = 0.0
        self.error_seen.connect(self._on_error)
        errorlog.on_new = self.error_seen.emit

    def _on_error(self, entry: dict):
        now = time.monotonic()
        if now - self._error_told < 600:               # at most one notice every ten minutes
            return
        self._error_told = now
        self.notify("Something went wrong",
                    f"{entry.get('source', 'The app')}: {entry.get('message', '')[:120]}. It was saved to the bug log "
                    "(About, Bug log).")

    def notify(self, title: str, text: str, buttons=()):
        text = str(text).replace("<", "‹").replace(">", "›")    # notifications would read <...> as formatting and hide it
        if getattr(self, "tray", None):
            notifier = getattr(self, "notifier", None)
            if not (notifier and notifier.send(title, text, buttons)):
                self.tray.showMessage(title, text, icons.app_icon(), 15000)
        else:
            self.toast(f"{title}: {text}")

    def _check_charge_reminder(self, st: dict):
        bat = st.get("battery") or {}
        if not (prefs.get("reminder_on", False) and bat.get("present") and bat.get("charge_limit") is None):
            return
        pct = int(prefs.get("reminder_pct", 80))
        if bat.get("status") == "Charging" and (bat.get("percent") or 0) >= pct:
            if not self._reminded:
                self._reminded = True
                self.notify(f"Battery is at {bat['percent']}%", f"You can unplug now (your reminder level is {pct}%).")
        elif bat.get("status") != "Charging":
            self._reminded = False

    # -- simple / advanced
    def register(self, w, advanced_only=False, simple_only=False):
        self._modal.append((w, advanced_only, simple_only))
        w.setVisible(self._wanted(advanced_only, simple_only))

    def _wanted(self, advanced_only, simple_only) -> bool:
        return (self.advanced or not advanced_only) and (not self.advanced or not simple_only)

    def set_advanced(self, on: bool, save: bool = True):
        self.advanced = on
        (self.adv_btn if on else self.simple_btn).setChecked(True)
        if save:
            prefs.put("advanced", on)
        alive = []
        for w, a, s_ in self._modal:
            try:
                w.setVisible(self._wanted(a, s_))
                alive.append((w, a, s_))
            except RuntimeError:       # widget was rebuilt and deleted
                pass
        self._modal = alive
        for p in self.pages.values():
            p.mode_changed()

    # -- API used by pages
    def component(self, cid: str) -> dict | None:
        if not self.software:
            return None
        return next((c for c in self.software["components"] if c["id"] == cid), None)

    def show_page(self, page: str = "", detach: bool = False):
        """Bring the window forward, on a page; with detach, start detaching the screen."""
        self.showNormal()
        self.activateWindow()
        if detach:
            self.goto("book")
            QTimer.singleShot(300, self.pages["book"].detach)
        elif page in self.nav:
            self.goto(page)

    def _show_tabs(self, key: str):
        keys = self.section_of[key]
        self.last_page[keys] = key
        self.tabs.blockSignals(True)
        if [self.tabs.tabData(i) for i in range(self.tabs.count())] != list(keys):
            while self.tabs.count():
                self.tabs.removeTab(0)
            for k in keys:
                i = self.tabs.addTab(TAB_NAMES.get(k, self.pages[k].title).replace("&", "&&"))
                self.tabs.setTabData(i, k)
        self.tabs.setCurrentIndex(keys.index(key))
        self.tabs.blockSignals(False)
        self.tab_row.setVisible(len(keys) > 1)

    def hideEvent(self, e):
        super().hideEvent(e)
        if hasattr(self, "timer"):
            self.timer.setInterval(HIDDEN_POLL_MS)         # in the tray: only alerts and the tooltip need this

    def showEvent(self, e):
        super().showEvent(e)
        if hasattr(self, "timer"):
            self.timer.setInterval(POLL_MS)
            self.refresh()

    def goto(self, key: str):
        self.nav[key].setChecked(True)
        self._show_tabs(key)
        self.stack.setCurrentWidget(self.pages[key])
        self.pages[key].on_show()
        if self.state:
            self.pages[key].update_state(self.state)

    def refresh(self):
        self.backend.call("get_state", ok=self._got_state, err=self._state_err)

    def _got_state(self, st):
        self.state = st
        self._record(st["thermal"])
        self._record_clocks(st.get("clocks") or {})
        self._check_charge_reminder(st)
        self._check_temperature(st["thermal"])
        d = st["device"]
        self.nav["book"].setVisible(d["family"] == "book" or d["has_dtx"])
        cur = self.stack.currentWidget()
        cur.update_state(st)
        self.status.setText("Background service: " + ("running" if self.backend.has_daemon else "not running"))
        self._update_tray()

    def _record(self, th: dict):
        for t in th["temps"]:
            self.history["t:" + t["label"]].append(t["celsius"])
        for f in th["fans"]:
            self.history["f:" + f["label"]].append(f["rpm"])
        for f in th["fan_levels"]:
            self.history["l:" + f["label"]].append(f["level"])
        self.history["thr"].append(th["throttle"]["level"])

    def _record_clocks(self, ck: dict):
        if ck.get("cpu"):
            self.history["c:cpu"].append(ck["cpu"]["avg_mhz"])
        if ck.get("gpu"):
            self.history["c:gpu"].append(ck["gpu"]["mhz"])
        if (ck.get("memory") or {}).get("total_mb"):
            self.history["c:mem"].append(ck["memory"]["used_mb"])

    def _state_err(self, msg):
        self.status.setText(msg)

    def _got_software(self, d):
        self.software = d
        self.distro_name = d["distro"]["name"]
        if self.state:
            self.pages[self._current_key()].update_state(self.state)

    def _current_key(self):
        return next(k for k, p in self.pages.items() if p is self.stack.currentWidget())

    def toast(self, msg: str):
        self.toast_label.setText(msg)
        self.toast_label.show()
        self.toast_timer.start()

    def run_job(self, title, action, args, on_done=None):
        dlg = JobDialog(self, self.backend, title, action, args, on_done)
        dlg.exec()

    def install(self, ids: list[str]):
        if not ids:
            self.toast("Nothing to install.")
            return

        def got(plan):
            if plan["blockers"]:
                confirm(self, "Can't install here", "\n".join(plan["blockers"]), "", "OK")
                return
            steps = "These commands will run as administrator:\n\n" + "\n".join(
                f"• {s['title']}\n    {s['describe']}" for s in plan["steps"])
            if plan["notes"]:
                steps += "\n\n" + "\n".join(plan["notes"])
            if plan["reboot"]:
                steps += "\n\nYou'll need to restart afterwards."
            unsupported = plan["level"] == "unsupported"
            if unsupported:
                ok = confirm_risk(self, "Unsupported system. Installing here is at your own risk",
                                  "This setup is not one linux-surface supports. It may work, but nobody tests it "
                                  "and a problem could leave the device unable to boot normally.",
                                  plan["risks"], steps, "Install anyway")
            else:
                ok = confirm(self, "Review installation", "Install the selected software?", steps, "Install")
            if ok:
                self.run_job("Installing", "install", {"ids": ids, "accept_unsupported": unsupported},
                             lambda ok, m: self.backend.call("get_software", ok=self._software_and_page))
        self.backend.call("plan_install", {"ids": ids}, ok=got, err=self.toast)

    def install_nvidia(self, on_done=None):
        """Plan the NVIDIA driver install, show it, then run it (in a terminal when Secure Boot needs prompts).
        `on_done(status, message)` hears how it went: done, failed, skipped, or terminal (still running there)."""
        in_setup = callable(on_done)               # a button's click passes False
        done = on_done if in_setup else (lambda status, msg: None)

        def got(info):
            try:
                start(info["plan"])
            except Exception as e:  # noqa: BLE001 - setup has to hear about it, or it waits for ever
                errorlog.record("window: NVIDIA installer", exc=e)
                self.toast(f"The NVIDIA installer couldn't start: {e}")
                done("failed", f"The installer couldn't start: {e}")

        def start(pl):
            if pl["blockers"]:
                if not in_setup:                                # setup shows the reason on the step's own line
                    confirm(self, "NVIDIA driver", "\n".join(pl["blockers"]), "", "OK")
                done("failed", "\n".join(pl["blockers"]))
                return
            detail = "\n".join(f"• {s['title']}\n    {s['describe']}" for s in pl["steps"])
            detail += "\n\n" + "\n".join(pl["notes"]) + "\n\nThings to know:\n" + "\n".join("• " + r for r in pl["risks"])
            where = ("It will open a terminal, because the installer has questions only you can answer."
                     if pl["interactive"] else "It runs inside the app.")
            if not confirm(self, "Install the NVIDIA driver?",
                           "This installs NVIDIA's own graphics driver for the discrete GPU.", detail + "\n\n" + where,
                           "Install"):
                done("skipped", "You chose not to install it.")
                return
            if pl["interactive"]:
                cmd = community.terminal_command(["bash", "-c", nvidia_mod.terminal_script(pl["steps"])])
                if not cmd:
                    notify(self, "No terminal found", "Open a terminal and run:\n\n" + nvidia_mod.terminal_script(pl["steps"]))
                    done("terminal", "Run the commands shown in a terminal, then restart.")
                    return
                subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.toast("Opened a terminal. Restart when it says it has finished, then complete the key screen.")
                done("terminal", "Finish it in the terminal that opened, then restart and complete the key screen.")
            else:
                def finished(ok, m):
                    self.refresh()
                    done("done" if ok else "failed", m)
                self.run_job("Installing NVIDIA driver", "install_nvidia", {}, finished)

        def failed(m):
            self.toast(m)
            done("failed", m)
        self.backend.call("get_nvidia", ok=got, err=failed)

    def _software_and_page(self, d):
        self._got_software(d)
        self.pages["software"].render(d)
