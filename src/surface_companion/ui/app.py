from __future__ import annotations

import argparse
import os
import sys

from PyQt6.QtCore import QObject, QTimer, pyqtSlot
from PyQt6.QtDBus import QDBusConnection
from PyQt6.QtWidgets import QApplication

from .. import errorlog, selfupdate
from . import theme
from .backend import Backend
from .main import MainWindow


class AppService(QObject):
    """Lets the desktop widget bring this window forward instead of starting a second copy."""
    def __init__(self, win):
        super().__init__()
        self.win = win

    @pyqtSlot(str, bool)
    def Show(self, page: str, detach: bool):
        self.win.show_page(page, detach)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="surface-companion")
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
    app = QApplication([sys.argv[0], *qt_args])
    for k in held:
        os.environ.pop(k, None)
    app.setApplicationName("Surface Companion")
    app.setDesktopFileName("surface-companion")
    app.setQuitOnLastWindowClosed(False)
    theme.apply(app)
    errorlog.install_hooks("window")
    win = MainWindow(Backend(session_bus=a.session_bus))
    win.listen_for_errors()
    if hasattr(app.styleHints(), "colorSchemeChanged"):
        app.styleHints().colorSchemeChanged.connect(lambda _: (theme.apply(app), win.restyle()))
    app.setQuitOnLastWindowClosed(win.tray is None)
    if not (a.hidden and win.tray):
        win.show()
    if a.page or a.detach:
        win.show_page(a.page, a.detach)
    bus = QDBusConnection.sessionBus()
    service = AppService(win)
    if bus.registerService("org.surfacecompanion.App"):
        bus.registerObject("/App", "org.surfacecompanion.App", service,
                           QDBusConnection.RegisterOption.ExportAllSlots)
    QTimer.singleShot(15000, win.start_autofix)          # per-user fixes at login, for every account
    gpu_timer = QTimer(win, interval=60000)
    gpu_timer.timeout.connect(win.watch_gpu_apps)
    gpu_timer.start()
    QTimer.singleShot(5000, win.watch_gpu_apps)
    if selfupdate.running_from_package():
        watcher = selfupdate.Watcher()
        update_timer = QTimer(win, interval=10000)
        update_timer.timeout.connect(lambda: watcher.check() and selfupdate.restart(win.isVisible()))
        update_timer.start()
    if not os.environ.get("SC_SKIP_WELCOME"):
        QTimer.singleShot(600, win.maybe_first_run)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
