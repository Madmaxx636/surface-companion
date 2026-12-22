from __future__ import annotations

import argparse
import os
import sys

from PyQt6.QtCore import QObject, QTimer, pyqtSlot
from PyQt6.QtDBus import QDBus, QDBusConnection, QDBusMessage
from PyQt6.QtWidgets import QApplication

from .. import errorlog, selfupdate
from . import theme
from .backend import Backend
from .. import __version__
from .main import MainWindow
from .widgets import FocusRings


APP_NAME = "org.surfacecompanion.App"


class AppService(QObject):
    """Lets the desktop widget, or a second launch, bring this window forward instead of starting another copy."""
    def __init__(self, win=None):
        super().__init__()
        self.win = win

    @pyqtSlot(str)
    def SetActivationToken(self, token: str):
        """A launcher's permission to take the focus (Wayland), used when the window is next raised."""
        if token:
            os.environ["XDG_ACTIVATION_TOKEN"] = token

    @pyqtSlot(str, bool)
    def Show(self, page: str, detach: bool):
        if self.win is not None:
            self.win.show_page(page, detach)


def hand_over(bus: QDBusConnection, page: str, detach: bool, hidden: bool) -> bool:
    """True when another copy is already running and has been asked to show itself (unless this launch is the silent
    one at login)."""
    if not bus.isConnected():
        return False
    owner = bus.interface().servicePid(APP_NAME)
    if not owner.isValid() or owner.value() == os.getpid():     # nobody, or this process before an update restart
        return False
    if hidden:
        return True
    token = os.environ.get("XDG_ACTIVATION_TOKEN", "")
    if token:               # without this launcher's token, Wayland only marks the running window as wanting attention
        first = QDBusMessage.createMethodCall(APP_NAME, "/App", APP_NAME, "SetActivationToken")
        first.setArguments([token])
        bus.call(first, QDBus.CallMode.Block, 5000)
    msg = QDBusMessage.createMethodCall(APP_NAME, "/App", APP_NAME, "Show")
    msg.setArguments([page or "", detach])
    return bus.call(msg, QDBus.CallMode.Block, 15000).type() != QDBusMessage.MessageType.ErrorMessage


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="surface-companion")
    ap.add_argument("--version", action="version", version=f"surface-companion {__version__}")
    ap.add_argument("--session-bus", action="store_true", help="talk to a daemon on the session bus (development)")
    ap.add_argument("--hidden", action="store_true", help="start in the tray without showing the window")
    ap.add_argument("--page", help="open this page of the window (for example: book)")
    ap.add_argument("--detach", action="store_true", help="open the Book page and start detaching the screen")
    a, qt_args = ap.parse_known_args(argv)
    # Qt opens the graphics device for every window it makes, even a plain label, and on a Surface Book that can be the
    # NVIDIA chip: the app then shows up as the thing that stops the screen from being detached. This window draws
    # with the CPU, so it is told not to open any. Set only for start-up so programs it launches are not affected.
    held = [k for k in ("QT_WAYLAND_CLIENT_BUFFER_INTEGRATION", "QT_XCB_GL_INTEGRATION") if k not in os.environ]
    for k in held:
        os.environ[k] = "none"
    app = QApplication(["surface-companion", *qt_args])    # the window's name on X11, matching the menu entry
    for k in held:
        os.environ.pop(k, None)
    app.setApplicationName("Surface Companion")
    app.setDesktopFileName("surface-companion")
    app.setQuitOnLastWindowClosed(False)
    bus = QDBusConnection.sessionBus()
    if hand_over(bus, a.page, a.detach, a.hidden):
        return 0
    service = AppService()                                  # claimed before the window is built, so two quick
    if bus.registerService(APP_NAME):                       # launches can't both get through
        bus.registerObject("/App", APP_NAME, service, QDBusConnection.RegisterOption.ExportAllSlots)
    theme.apply(app)
    rings = FocusRings()
    app.installEventFilter(rings)
    errorlog.install_hooks("window")
    win = MainWindow(Backend(session_bus=a.session_bus))
    win.listen_for_errors()
    def restyle(*_):
        theme.apply(app)
        win.restyle()
    if hasattr(app.styleHints(), "colorSchemeChanged"):
        app.styleHints().colorSchemeChanged.connect(restyle)
    theme.AccentWatcher(restyle, parent=win)
    app.setQuitOnLastWindowClosed(win.tray is None)
    if not (a.hidden and win.tray):
        win.show()
    if a.page or a.detach:
        win.show_page(a.page, a.detach)
    service.win = win
    QTimer.singleShot(15000, win.start_autofix)          # per-user fixes at login, for every account
    gpu_timer = QTimer(win, interval=60000)
    gpu_timer.timeout.connect(win.watch_gpu_apps)
    gpu_timer.start()
    QTimer.singleShot(5000, win.watch_gpu_apps)
    QTimer.singleShot(8000, win.tell_about_sleep_test)
    if selfupdate.running_from_package():
        watcher = selfupdate.Watcher()
        update_timer = QTimer(win, interval=10000)
        update_timer.timeout.connect(lambda: not win.setup_open and watcher.check()
                                     and selfupdate.restart(win.isVisible()))
        update_timer.start()
    if not os.environ.get("SC_SKIP_WELCOME"):
        QTimer.singleShot(600, win.maybe_first_run)
    code = app.exec()
    app.removeEventFilter(rings)            # left installed, it is called while Python is tearing down and crashes
    return code


if __name__ == "__main__":
    sys.exit(main())
