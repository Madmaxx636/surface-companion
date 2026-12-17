import os

from conftest import put

from surface_companion import selfupdate


def installed(root, version):
    put(root, f"{selfupdate.PACKAGE_DIR}/__init__.py", f'"""x"""\n__version__ = "{version}"\n')


def test_reads_the_installed_version(root):
    assert selfupdate.installed_version() is None
    installed(root, "0.13.1")
    assert selfupdate.installed_version() == "0.13.1"


def test_restarts_only_after_the_new_version_has_settled(root, monkeypatch):
    monkeypatch.setattr(selfupdate, "package_manager_busy", lambda: False)
    w = selfupdate.Watcher("0.13.0")
    installed(root, "0.13.0")
    assert w.check() is False                    # same version: nothing to do
    installed(root, "0.13.1")
    assert w.check() is False                    # just appeared: wait a round
    assert w.check() is True                     # unchanged since: go


def test_waits_while_the_package_manager_is_still_working(root, monkeypatch):
    busy = [True]
    monkeypatch.setattr(selfupdate, "package_manager_busy", lambda: busy[0])
    w = selfupdate.Watcher("0.13.0")
    installed(root, "0.13.1")
    assert [w.check(), w.check()] == [False, False]
    busy[0] = False
    assert w.check() is True


def test_a_further_update_while_waiting_restarts_the_wait(root, monkeypatch):
    monkeypatch.setattr(selfupdate, "package_manager_busy", lambda: False)
    w = selfupdate.Watcher("0.13.0")
    installed(root, "0.13.1")
    w.check()
    installed(root, "0.13.2")
    assert w.check() is False and w.check() is True


def test_restart_keeps_the_tray_only_state(monkeypatch):
    seen = []
    monkeypatch.setattr(os, "execv", lambda f, a: seen.append((f, a)))
    selfupdate.restart(visible=False)
    selfupdate.restart(visible=True)
    assert seen == [(selfupdate.LAUNCHER, [selfupdate.LAUNCHER, "--hidden"]), (selfupdate.LAUNCHER, [selfupdate.LAUNCHER])]


def test_a_source_checkout_is_never_replaced():
    assert selfupdate.running_from_package() is False
