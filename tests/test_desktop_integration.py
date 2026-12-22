"""How the app sits in the desktop: menu entry, System Settings, software centres, manual pages, tab completion and
the package's install scripts."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from surface_companion import __version__
from surface_companion.ui.main import SECTIONS

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data"
PAGES = [key for _, _, keys in SECTIONS for key in keys]


def test_completion_manual_and_menu_entries_name_the_pages_that_exist():
    for script in ("surface-companion", "surface-companion-ctl"):
        words = re.search(r'compgen -W "(overview[^"]*)"', (DATA / "completions" / script).read_text()).group(1)
        assert words.split() == PAGES, script
    manual = (DATA / "man/surface-companion.1").read_text()
    assert all(re.search(rf"\b{page}\b", manual) for page in PAGES)
    actions = re.findall(r"^Exec=surface-companion --page (\S+)$", (DATA / "surface-companion.desktop").read_text(), re.M)
    assert actions and set(actions) <= set(PAGES)


@pytest.mark.skipif(not shutil.which("desktop-file-validate"), reason="desktop-file-validate is not installed")
def test_menu_entries_are_valid():
    files = [str(DATA / f) for f in ("surface-companion.desktop", "surface-companion-autostart.desktop")]
    r = subprocess.run(["desktop-file-validate", *files], capture_output=True, text=True)
    assert r.returncode == 0 and not r.stdout.strip(), r.stdout


@pytest.mark.skipif(not shutil.which("appstreamcli"), reason="appstreamcli is not installed")
def test_software_centre_metadata_is_valid():
    r = subprocess.run(["appstreamcli", "validate", "--no-net", str(DATA / "surface-companion.metainfo.xml")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_both_installers_ship_and_remove_the_desktop_pieces():
    deb = (REPO / "packaging/build-deb.sh").read_text()
    script = (REPO / "install.sh").read_text()
    for path in ("/usr/share/plasma/systemsettings/externalmodules/kcm_surface_companion.desktop",
                 "/usr/share/metainfo/io.github.madmaxx636.surface_companion.metainfo.xml",
                 "/usr/share/bash-completion/completions/surface-companion"):
        assert path.lstrip("/").rsplit("/", 1)[0] in deb, path
        assert script.count(path) >= 2, path                                              # installed and removed
    for tool in ("surface-companion-steam", "surface-companion-game"):
        assert f"/usr/bin/{tool}" in script and f"usr/bin/{tool}" in deb


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    """The .deb, built from a copy of the source so the repository's dist folder is left alone."""
    if not shutil.which("dpkg-deb"):
        pytest.skip("dpkg-deb is not installed")
    copy = tmp_path_factory.mktemp("deb")
    for name in ("src", "data", "packaging", "README.md", "CHANGELOG.md", "LICENSE"):
        source = REPO / name
        if source.is_dir():
            shutil.copytree(source, copy / name, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy(source, copy / name)
    subprocess.run(["bash", str(copy / "packaging/build-deb.sh")], check=True, capture_output=True, text=True)
    return next((copy / "dist").glob("*.deb")), copy


def test_the_package_holds_the_manual_completion_and_settings_entry(package):
    deb, _ = package
    listing = subprocess.run(["dpkg-deb", "-c", str(deb)], capture_output=True, text=True, check=True).stdout
    for path in ("man1/surface-companion.1.gz", "man1/surface-companion-ctl.1.gz", "man8/surface-companiond.8.gz",
                 "man1/surface-companion-gpu.1.gz", "man1/surface-companion-steam.1.gz",
                 "man1/surface-companion-game.1.gz -> surface-companion-steam.1.gz",
                 "bash-completion/completions/surface-companion-ctl",
                 "externalmodules/kcm_surface_companion.desktop", "metainfo/io.github.madmaxx636"):
        assert path in listing, path


def test_the_package_scripts_parse_and_leave_a_switched_off_service_off(package, tmp_path):
    deb, _ = package
    subprocess.run(["dpkg-deb", "-e", str(deb), str(tmp_path)], check=True)
    for name in ("postinst", "prerm", "postrm"):
        assert subprocess.run(["sh", "-n", str(tmp_path / name)]).returncode == 0, name
    postinst = (tmp_path / "postinst").read_text()
    # the Debian helpers remember what the person switched off; plain "systemctl enable" would switch it back on
    assert "deb-systemd-helper --quiet was-enabled" in postinst and "systemctl enable" not in postinst
    control = (tmp_path / "control").read_text()
    assert re.search(r"^Depends:.*\bpkexec\b", control, re.M)           # the password boxes need it


def test_the_panel_icon_is_one_colour_and_installed_both_ways():
    icon = (DATA / "surface-companion-symbolic.svg").read_text()
    assert set(re.findall(r'fill:([^;"]+)', icon)) == {"currentColor"} and 'id="current-color-scheme"' in icon
    path = "usr/share/icons/hicolor/symbolic/apps/surface-companion-symbolic.svg"
    assert path in (REPO / "packaging/build-deb.sh").read_text()
    assert (REPO / "install.sh").read_text().count("/" + path) >= 2


def test_the_usual_shortcuts_and_the_window_size_is_remembered(root, monkeypatch):
    from PyQt6.QtGui import QShortcut

    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    assert {s.key().toString() for s in w.findChildren(QShortcut)} >= {"Ctrl+Q", "Ctrl+W", "F5"}
    w.resize(780, 610)                 # fits the test screen
    w.close()
    assert saved.get("window")
    app2, again, _ = _win(monkeypatch, saved=saved)
    assert (again.width(), again.height()) == (780, 610)


@pytest.mark.skipif(not shutil.which("deb-systemd-helper"), reason="deb-systemd-helper is not installed")
def test_services_come_back_after_a_reinstall_and_stay_off_when_switched_off(package, tmp_path):
    """The package's own install and removal scripts, run in a fake root; system commands are stubs that only log."""
    deb, _ = package
    ctl, root, stubs, log = tmp_path / "ctl", tmp_path / "root", tmp_path / "bin", tmp_path / "calls"
    subprocess.run(["dpkg-deb", "-e", str(deb), str(ctl)], check=True)
    units = root / "usr/lib/systemd/system"
    for folder in (units, root / "etc/systemd/system", root / "var/lib/systemd", stubs):
        folder.mkdir(parents=True)
    for unit in [*DATA.glob("surface-companion*.service"), *DATA.glob("surface-companion*.timer")]:
        shutil.copy(unit, units)
    for name in ("systemctl", "systemd-run", "deb-systemd-invoke", "dbus-send", "python3", "gtk-update-icon-cache",
                 "update-desktop-database", "rm"):
        stub = stubs / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n')
        stub.chmod(0o755)
    for name in ("postinst", "prerm", "postrm"):
        text = (ctl / name).read_text().replace("/var/lib/surface-companion", str(root / "var/lib/surface-companion"))
        text = text.replace("/proc/self/cgroup", str(tmp_path / "cgroup"))         # which service runs the script
        (ctl / name).write_text(text.replace("[ -d /run/systemd/system ]", "true"))
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "DPKG_ROOT": str(root), "DPKG_MAINTSCRIPT_PACKAGE": "surface-companion"}

    def run(script, *args):
        log.write_text("")
        subprocess.run(["sh", str(ctl / script), *args], env=env, check=True, capture_output=True)
        return log.read_text()

    def switched_on():
        return sorted(link.name for link in (root / "etc/systemd/system").glob("*.wants/*"))

    def remove_and_install_again():
        run("prerm", "remove")
        run("postrm", "remove")
        run("postinst", "configure", "0.1")

    everything = ["surface-companion-update.timer", "surface-companion-watch.service", "surface-companion.service"]
    calls = run("postinst", "configure", "")
    assert switched_on() == everything
    assert "deb-systemd-invoke restart surface-companion.service" in calls
    assert "deb-systemd-invoke start surface-companion-update.timer" in calls      # a restart would update mid-install
    remove_and_install_again()
    assert switched_on() == everything
    (root / "etc/systemd/system/timers.target.wants/surface-companion-update.timer").unlink()     # switched off by hand
    run("postinst", "configure", "0.1")
    assert switched_on() == everything[1:]
    remove_and_install_again()
    assert switched_on() == everything[1:]
    run("prerm", "remove")
    run("postrm", "remove")
    run("postrm", "purge")                          # purging forgets the choice
    run("postinst", "configure", "")
    assert switched_on() == everything

    # an older version's "Update" runs apt inside the service: restarting it there and then would kill apt
    (tmp_path / "cgroup").write_text("0::/system.slice/surface-companion.service\n")
    calls = run("postinst", "configure", "0.1")
    assert "deb-systemd-invoke restart surface-companion.service" not in calls
    assert "systemd-run" in calls and "wait_for_package_manager" in calls
    assert "deb-systemd-invoke restart surface-companion-watch.service" in calls
    (tmp_path / "cgroup").write_text("0::/system.slice/surface-companion-update.service\n")     # the updater's own unit
    assert "deb-systemd-invoke restart surface-companion.service" in run("postinst", "configure", "0.1")


def test_the_keyboard_shows_where_it_is_and_a_click_does_not(root, monkeypatch):
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QFocusEvent

    from surface_companion.ui.widgets import FocusRings
    from test_ui import _win
    app, w, _ = _win(monkeypatch)
    rings = FocusRings()
    app.installEventFilter(rings)

    def focus(widget, reason, kind=QEvent.Type.FocusIn):
        # sent rather than asked for: which window is active depends on what other tests have left open
        app.sendEvent(widget, QFocusEvent(kind, reason))
    try:
        focus(w.adv_btn, Qt.FocusReason.TabFocusReason)
        assert rings.target() is w.adv_btn
        focus(w.adv_btn, Qt.FocusReason.TabFocusReason, QEvent.Type.FocusOut)
        assert rings.target() is None
        focus(w.simple_btn, Qt.FocusReason.BacktabFocusReason)
        assert rings.target() is w.simple_btn
        focus(w.adv_btn, Qt.FocusReason.MouseFocusReason)          # a click elsewhere takes it away
        assert rings.target() is None
    finally:
        rings.clear()
        app.removeEventFilter(rings)


def test_switches_and_sliders_are_named_for_screen_readers():
    from surface_companion.ui.widgets import Row, SliderRow, Toggle
    from test_ui import _app
    app = _app()                      # held: a freed application takes the process with it
    assert app
    row = Row("Apply fixes automatically", "Keeps them in place", Toggle())
    assert row.control.accessibleName() == "Apply fixes automatically"
    row.set_desc("Off")
    assert row.control.accessibleDescription() == "Off"
    slider = SliderRow()
    holder = Row("Screen brightness", "", slider)
    assert slider.slider.accessibleName() == "Screen brightness" and holder.control is slider


def test_a_stopped_service_is_started_with_a_button(root, monkeypatch):
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QPushButton

    from surface_companion import sysfs
    from test_ui import _base_state, _win
    app, w, _ = _win(monkeypatch)
    w.backend.has_daemon = False
    page = w.pages["overview"]
    page.update_state(_base_state())
    runs = []
    monkeypatch.setattr(sysfs, "run", lambda argv, timeout=10, **kw: runs.append(list(argv))
                        or subprocess.CompletedProcess(argv, 0, "", ""))
    next(b for b in page.findChildren(QPushButton) if b.text() == "Start it").click()
    wanted = ["systemctl", "restart", "surface-companion.service"]
    for _ in range(200):
        if wanted in runs:
            break
        QTest.qWait(20)
    assert wanted in runs


@pytest.mark.parametrize("module, name", [("surface_companion", "surface-companion"),
                                          ("surface_companion.ctl", "surface-companion-ctl"),
                                          ("surface_companion.daemon.service", "surface-companiond")])
def test_commands_answer_version_and_help(module, name):
    env = {**os.environ, "PYTHONPATH": str(REPO / "src"), "QT_QPA_PLATFORM": "offscreen"}

    def run(flag):
        return subprocess.run([sys.executable, "-m", module, flag], env=env, capture_output=True, text=True, timeout=60)
    version = run("--version")
    assert version.returncode == 0 and version.stdout.strip() == f"{name} {__version__}"
    usage = run("--help")
    assert usage.returncode == 0 and name in usage.stdout


def test_the_helper_commands_explain_themselves_instead_of_running_help():
    env = {**os.environ, "PYTHONPATH": str(REPO / "src")}
    for argv, name in (([sys.executable, "-m", "surface_companion.steamgs", "--help"], "surface-companion-steam"),
                       ([sys.executable, "-m", "surface_companion.steamgs", "--game", "--help"], "surface-companion-game"),
                       (["sh", str(DATA / "surface-companion-gpu"), "--help"], "surface-companion-gpu")):
        r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0 and r.stdout.startswith(f"Usage: {name} "), (name, r.stdout, r.stderr)
    assert subprocess.run(["sh", str(DATA / "surface-companion-gpu")], capture_output=True).returncode == 2
