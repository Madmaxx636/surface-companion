"""Part B: fixes the Installation-and-Setup page recommends for every model, and the Surface Book detach daemon."""
import subprocess

import pytest

from conftest import put
from surface_companion import device, fixes, sysfs
from surface_companion.fixes import general
from surface_companion.fixes.base import MARK, Ctx
from surface_companion.pkg import distro as dist, planner


def dev(model="Surface Laptop 3", cpu="intel"):
    return device.Device(vendor="Microsoft Corporation", model=model, family="book" if "Book" in model else "laptop",
                         cpu_vendor=cpu, is_surface=True, surface_kernel=True)


def ctx(family="debian", model="Surface Laptop 3", cpu="intel", distro_id=None, immutable=False):
    return Ctx(dev(model, cpu), dist.Distro(id=distro_id or {"debian": "ubuntu"}.get(family, family), family=family,
                                            immutable=immutable))


class Sys:
    """Fake commands: package database, systemctl enablement, timedatectl."""
    def __init__(self, monkeypatch, pkgs=(), enabled=(), tools=(), local_rtc=False, users=()):
        self.pkgs, self.enabled, self.local_rtc, self.runs, self.sh = set(pkgs), set(enabled), local_rtc, [], []
        monkeypatch.setattr(sysfs, "have", lambda c: c in tools)
        monkeypatch.setattr(planner, "active_session_users", lambda: list(users))

        def run(argv, timeout=10, **kw):
            self.runs.append(list(argv))
            ok = lambda out="": subprocess.CompletedProcess(argv, 0, out, "")    # noqa: E731
            if argv[0] == "dpkg-query":
                return ok("install ok installed|1.0") if argv[-1] in self.pkgs else subprocess.CompletedProcess(argv, 1, "", "")
            if argv[0] in ("rpm", "pacman"):
                return ok("x 1.0" if argv[0] == "pacman" else "1.0") if argv[-1] in self.pkgs else subprocess.CompletedProcess(argv, 1, "", "")
            if argv[0] == "systemctl" and "is-enabled" in argv:
                return ok("enabled\n" if argv[-1] in self.enabled else "disabled\n")
            if argv[:2] == ["timedatectl", "show"]:
                return ok("yes\n" if self.local_rtc else "no\n")
            return ok()
        monkeypatch.setattr(sysfs, "run", run)

        def sh(argv, log, timeout=300):
            self.sh.append(list(argv))
            if argv[0] in ("apt-get", "dnf"):
                self.pkgs.update(a for a in argv[3:])
            if argv[0] == "pacman":
                self.pkgs.update(argv[4:])
            if argv[:2] == ["systemctl", "enable"] or argv[:3] == ["systemctl", "--global", "enable"]:
                self.enabled.add(argv[-1])
            if argv[:2] == ["systemctl", "disable"] or argv[:3] == ["systemctl", "--global", "disable"]:
                self.enabled.discard(argv[-1])
            if argv[:2] == ["timedatectl", "set-local-rtc"]:
                self.local_rtc = argv[2] == "1"
        monkeypatch.setattr(general, "sh", sh)


def rows(c):
    return {r["id"]: r for r in fixes.evaluate(c)}


# ---------------------------------------------------------------- Fedora default kernel watchdog

def test_fedora_watchdog_is_recommended_installs_enables_and_undoes(root, monkeypatch):
    put(root, "/boot/vmlinuz-6.9.1-1.surface.fc40.x86_64", "")
    s = Sys(monkeypatch, tools=("dnf", "linux-surface-default-watchdog.py"))
    c = ctx("fedora")
    r = rows(c)["fedora-default-kernel"]
    assert r["level"] == "recommended" and r["status"] == "available" and r["source"].endswith("Installation-and-Setup")
    general.watchdog_apply(c, lambda l: None)
    assert s.sh == [["dnf", "install", "-y", "kernel-surface-default-watchdog"],
                    ["systemctl", "enable", "--now", "linux-surface-default-watchdog.path"],
                    ["linux-surface-default-watchdog.py"]]
    assert rows(c)["fedora-default-kernel"]["status"] == "applied"
    general.watchdog_revert(c, lambda l: None)
    assert s.sh[-1] == ["systemctl", "disable", "--now", "linux-surface-default-watchdog.path"]
    assert "kernel-surface-default-watchdog" in s.pkgs                                       # package left alone


def test_fedora_watchdog_skips_install_when_present_and_is_not_offered_elsewhere(root, monkeypatch):
    put(root, "/boot/vmlinuz-6.9.1-1.surface.fc40.x86_64", "")
    s = Sys(monkeypatch, pkgs={"kernel-surface-default-watchdog"}, tools=("dnf",))
    general.watchdog_apply(ctx("fedora"), lambda l: None)
    assert s.sh == [["systemctl", "enable", "--now", "linux-surface-default-watchdog.path"]]
    assert "fedora-default-kernel" not in rows(ctx("debian"))
    assert "fedora-default-kernel" not in rows(ctx("fedora", immutable=True))                 # Silverblue: rpm-ostree
    (root / "boot/vmlinuz-6.9.1-1.surface.fc40.x86_64").unlink()
    assert "fedora-default-kernel" not in rows(ctx("fedora"))                                 # no surface kernel yet


# ---------------------------------------------------------------- dual-boot clock

def test_dualboot_clock_only_with_windows_and_never_recommended(root, monkeypatch):
    s = Sys(monkeypatch, tools=("timedatectl",))
    assert "dualboot-clock" not in rows(ctx())
    put(root, "/boot/efi/EFI/Microsoft/Boot/bootmgfw.efi", "")
    r = rows(ctx())["dualboot-clock"]
    assert r["level"] == "optional" and r["status"] == "available"
    general.rtc_apply(ctx(), lambda l: None)
    assert s.sh == [["timedatectl", "set-local-rtc", "1"], ["hwclock", "--systohc", "--localtime"]]
    assert rows(ctx())["dualboot-clock"]["status"] == "applied"
    general.rtc_revert(ctx(), lambda l: None)
    assert s.sh[-1] == ["timedatectl", "set-local-rtc", "0"] and not s.local_rtc


# ---------------------------------------------------------------- Firefox touch on X11

TOUCH = 'I: Bus=0003\nN: Name="IPTS Touchscreen"\nH: Handlers=mouse0 event5\n'


def test_firefox_xinput2_needs_firefox_and_a_touchscreen(root, monkeypatch):
    Sys(monkeypatch, tools=("firefox",))
    assert "firefox-x11-touch" not in rows(ctx())                                              # no touchscreen
    put(root, "/proc/bus/input/devices", TOUCH)
    r = rows(ctx())["firefox-x11-touch"]
    assert r["level"] == "optional" and r["status"] == "available" and "Wayland" in r["summary"]
    Sys(monkeypatch, tools=())
    assert "firefox-x11-touch" not in rows(ctx())                                              # no Firefox


def test_xinput2_adds_two_marked_lines_and_undo_removes_only_those(root, monkeypatch):
    put(root, "/etc/environment", 'PATH="/usr/bin"\nLANG=en_US.UTF-8\n')
    general.xinput2_apply(ctx(), lambda l: None)
    text = (root / "etc/environment").read_text()
    assert text == f'PATH="/usr/bin"\nLANG=en_US.UTF-8\n{MARK.strip()}\nMOZ_USE_XINPUT2=1\n'
    assert general.xinput2_detect(ctx()) == "applied"
    general.xinput2_apply(ctx(), lambda l: None)                                               # idempotent
    assert (root / "etc/environment").read_text() == text
    with open(root / "etc/environment", "a") as fh:
        fh.write("EDITOR=vim\n")                                                               # added after us
    general.xinput2_revert(ctx(), lambda l: None)
    assert (root / "etc/environment").read_text() == 'PATH="/usr/bin"\nLANG=en_US.UTF-8\nEDITOR=vim\n'
    assert general.xinput2_detect(ctx()) == "available"


def test_xinput2_set_by_you_counts_as_applied_and_is_never_removed(root):
    put(root, "/etc/environment", "MOZ_USE_XINPUT2=1\n")
    assert general.xinput2_detect(ctx()) == "applied"
    with pytest.raises(RuntimeError, match="not added by this app"):
        general.xinput2_revert(ctx(), lambda l: None)
    assert (root / "etc/environment").read_text() == "MOZ_USE_XINPUT2=1\n"


def test_xinput2_creates_the_file_when_missing(root):
    general.xinput2_apply(ctx(), lambda l: None)
    assert (root / "etc/environment").read_text().endswith("MOZ_USE_XINPUT2=1\n")
    general.xinput2_revert(ctx(), lambda l: None)
    assert (root / "etc/environment").read_text() == ""


# ---------------------------------------------------------------- base packages

@pytest.mark.parametrize("family,distro_id,cpu,want", [
    ("debian", "ubuntu", "intel", ["intel-microcode", "linux-firmware"]),
    ("debian", "ubuntu", "amd", ["amd64-microcode", "linux-firmware"]),
    ("debian", "debian", "intel", ["intel-microcode", "firmware-linux"]),
    ("arch", "arch", "intel", ["intel-ucode", "linux-firmware"]),
    ("arch", "arch", "amd", ["amd-ucode", "linux-firmware"]),
    ("fedora", "fedora", "intel", ["microcode_ctl", "linux-firmware"]),
    ("fedora", "fedora", "amd", ["linux-firmware"]),                                           # AMD microcode ships in linux-firmware
    ("suse", "opensuse", "intel", []),
])
def test_base_package_names_per_distribution(family, distro_id, cpu, want):
    assert general.base_packages(ctx(family, cpu=cpu, distro_id=distro_id)) == want


def test_base_packages_installs_only_what_is_missing(root, monkeypatch):
    s = Sys(monkeypatch, pkgs={"linux-firmware"})
    r = rows(ctx())["base-packages"]
    assert r["level"] == "recommended" and r["status"] == "available" and r["note"] == "Missing: intel-microcode."
    general.base_apply(ctx(), lambda l: None)
    assert s.sh == [["apt-get", "install", "-y", "intel-microcode"]]
    assert rows(ctx())["base-packages"]["status"] == "applied"
    s = Sys(monkeypatch, pkgs={"linux-firmware"})
    general.base_apply(ctx("arch", distro_id="arch"), lambda l: None)
    assert s.sh == [["pacman", "-S", "--needed", "--noconfirm", "intel-ucode"]]
    assert "base-packages" not in rows(ctx("suse", distro_id="opensuse"))


# ---------------------------------------------------------------- Surface Book detach daemon

def test_book_dtx_is_recommended_on_books_once_installable_and_enables_it_for_every_account(root, monkeypatch):
    c = ctx(model="Surface Book 2")
    s = Sys(monkeypatch, users=("lane",))
    monkeypatch.setattr(planner, "repo_present", lambda d: False)
    assert "book-dtx" not in rows(c)                                                           # no repo, not installed
    monkeypatch.setattr(planner, "repo_present", lambda d: True)
    r = rows(c)["book-dtx"]
    assert r["level"] == "recommended" and r["status"] == "available"
    general.dtx_apply(c, lambda l: None)
    assert s.sh == [["apt-get", "install", "-y", "surface-dtx-daemon"],
                    ["systemctl", "enable", "--now", "surface-dtx-daemon.service"],
                    ["systemctl", "--global", "enable", "surface-dtx-userd.service"]]
    assert ["systemctl", "--user", "--machine=lane@.host", "start", "surface-dtx-userd.service"] in s.runs
    assert "book-dtx" not in rows(ctx(model="Surface Laptop 3"))


def test_book_dtx_detects_from_both_units_and_undo_disables_them(root, monkeypatch):
    c = ctx(model="Surface Book 3")
    put(root, "/usr/lib/systemd/system/surface-dtx-daemon.service", "")
    s = Sys(monkeypatch, enabled={"surface-dtx-daemon.service"}, users=("lane",))
    assert general.dtx_detect(c) == "available"                                                # user helper off
    s.enabled.add("surface-dtx-userd.service")
    assert general.dtx_detect(c) == "applied"
    general.dtx_revert(c, lambda l: None)
    assert s.enabled == set()
    assert ["systemctl", "--user", "--machine=lane@.host", "stop", "surface-dtx-userd.service"] in s.runs
    general.dtx_apply(c, lambda l: None)
    assert not any(a[0] == "apt-get" for a in s.sh)                                            # already installed


def test_recommended_part_b_fixes_are_picked_up_by_auto_apply(root, monkeypatch):
    from surface_companion.fixes import auto
    Sys(monkeypatch, pkgs={"linux-firmware"}, tools=("timedatectl", "firefox"))
    put(root, "/boot/efi/EFI/Microsoft/Boot/bootmgfw.efi", "")
    put(root, "/proc/bus/input/devices", TOUCH)
    planned = {r["id"] for r, _ in auto.plan(fixes.evaluate(ctx()), auto.blank())}
    assert "base-packages" in planned
    assert not planned & {"dualboot-clock", "firefox-x11-touch"}                               # optional: only if kept
