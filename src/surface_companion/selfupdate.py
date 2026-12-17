"""Notice that the installed package is newer than the running window, and restart into it.

An update replaces the files on disk, but a window that is already open keeps running the old code (and the old
version shows in its About page) until it is closed and opened again. The window checks the installed version now and
then and, once it differs and the package manager has finished, starts the new one in its place.
"""
from __future__ import annotations

import os
import re
import sys

from . import __version__, sysfs

PACKAGE_DIR = "/usr/lib/surface-companion/surface_companion"
LAUNCHER = "/usr/bin/surface-companion"


def running_from_package() -> bool:
    """Only an installed copy is replaced by an update; a run from a source checkout never is."""
    return os.path.realpath(os.path.dirname(__file__)) == os.path.realpath(PACKAGE_DIR)


def installed_version() -> str | None:
    text = sysfs.read(f"{PACKAGE_DIR}/__init__.py")
    m = re.search(r'^__version__\s*=\s*"([^"]+)"', text or "", re.M)
    return m.group(1) if m else None


def package_manager_busy() -> bool:
    return any(sysfs.run(["pgrep", "-x", name]).returncode == 0 for name in ("dpkg", "apt", "apt-get", "dnf", "pacman"))


class Watcher:
    """Call check() on a timer; it returns True once, when it is time to restart."""

    def __init__(self, running: str = __version__):
        self.running = running
        self._seen: str | None = None

    def check(self) -> bool:
        new = installed_version()
        if not new or new == self.running:
            self._seen = None
            return False
        if new != self._seen or package_manager_busy():          # wait until the files stop changing
            self._seen = new
            return False
        return True


def restart(visible: bool, argv: list[str] | None = None) -> None:
    """Replace this process with the installed launcher, keeping the tray-only state."""
    args = [LAUNCHER, *(argv if argv is not None else ([] if visible else ["--hidden"]))]
    sys.stdout.flush()
    os.execv(args[0], args)
