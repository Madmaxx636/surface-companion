"""Surface Book NVIDIA GPU: runtime power management, persistenced, sleep hooks and the detach guard."""
import getpass
import os
import subprocess
import sys
import time

import pytest

from conftest import put
from surface_companion import device, fixes, sysfs
from surface_companion.fixes import auto, base, dgpu, models
from surface_companion.fixes.base import MARK, Ctx
from surface_companion.hw import book
from surface_companion.pkg import distro as dist, planner

ADDR = "0000:02:00.0"
CONF = """[log]
level = "info"

[handler]
[handler.detach]
exec = "./detach.sh"
#timeout = <numeric>

[handler.detach_abort]
exec = "./attach.sh"

[handler.attach]
exec = "./attach.sh"
"""


def ctx(model="Surface Book 2"):
    return Ctx(device.Device(vendor="Microsoft Corporation", model=model, family="book", cpu_vendor="intel",
                             is_surface=True), dist.Distro(id="ubuntu", family="debian"))


class W:
    def __init__(self, monkeypatch, root, enabled=(), active=(), modules=("nvidia",), tools=()):
        self.enabled, self.active, self.sh, self.runs = set(enabled), set(active), [], []
        monkeypatch.setattr(sysfs, "have", lambda c: c in tools)
        monkeypatch.setattr(planner, "active_session_users", lambda: [])
        # a discrete GPU
        g = root / f"sys/bus/pci/devices/{ADDR}"
        (g / "power").mkdir(parents=True, exist_ok=True)
        for f, v in (("vendor", "0x10de"), ("class", "0x030200"), ("power/control", "on"), ("power/runtime_status", "active")):
            (g / f).write_text(v)

        def run(argv, timeout=10, **kw):
            self.runs.append(list(argv))
            out = ""
            if argv[:3] == ["modinfo", "-F", "name"]:
                ok = argv[3] in modules
                return subprocess.CompletedProcess(argv, 0 if ok else 1, argv[3] if ok else "", "")
            if argv[:2] == ["systemctl", "is-enabled"]:
                out = ("enabled\n" if argv[2] in self.enabled else
                       "static\n" if argv[2] in getattr(self, "static", ()) else "disabled\n")
            if argv[:2] == ["systemctl", "is-active"]:
                out = "active\n" if argv[2] in self.active else "inactive\n"
            return subprocess.CompletedProcess(argv, 0, out, "")
        monkeypatch.setattr(sysfs, "run", run)

        def sh_(argv, log, timeout=300):
            self.sh.append(list(argv))
            if argv[:2] == ["systemctl", "disable"]:
                self.enabled -= set(argv[-1:]) if "--now" in argv else set(argv[2:])
                self.active -= set(argv[-1:])
            if argv[:2] == ["systemctl", "enable"]:
                self.enabled |= set(argv[-1:]) if "--now" in argv else set(argv[2:])
                if "--now" in argv:
                    self.active |= set(argv[-1:])
        for mod in (dgpu, base, models):
            monkeypatch.setattr(mod, "sh", sh_)


def rows(c):
    return {r["id"]: r for r in fixes.evaluate(c)}


# ---------------------------------------------------------------- runtime power management

B3 = "Surface Book 3"     # Turing: runtime power management is only ever offered for these


def test_power_save_needs_a_book_with_a_gpu_and_the_nvidia_module(root, monkeypatch):
    W(monkeypatch, root, modules=())
    assert "dgpu-power-save" not in rows(ctx(B3))
    W(monkeypatch, root)
    r = rows(ctx(B3))["dgpu-power-save"]
    assert r["level"] == "optional" and r["reboot"] and r["source"].endswith("Runtime-Power-Management")
    assert "dgpu-power-save" not in {x["id"] for x, _ in auto.plan(fixes.evaluate(ctx(B3)), auto.blank())}
    assert "dgpu-power-save" not in rows(ctx("Surface Laptop 3"))
    assert "dgpu-power-save" not in rows(ctx("Surface Book 2"))       # Pascal: never


def test_power_save_writes_the_wiki_files_and_undoes_them(root, monkeypatch):
    w = W(monkeypatch, root)
    dgpu.pm_apply(ctx(B3), lambda l: None)
    mp = (root / "etc/modprobe.d/surface-companion-dgpu.conf").read_text()
    assert "options nvidia NVreg_DynamicPowerManagement=0x02" in mp and "options nvidia_drm modeset=0" in mp
    ud = (root / "etc/udev/rules.d/80-surface-companion-nvidia-pm.rules").read_text()
    assert ud.count('ATTR{vendor}=="0x10de"') == 6 and 'ACTION=="unbind"' in ud and ud.startswith(MARK)
    assert ["udevadm", "control", "--reload"] in w.sh
    assert (root / f"sys/bus/pci/devices/{ADDR}/power/control").read_text() == "auto"
    assert rows(ctx(B3))["dgpu-power-save"]["status"] == "applied"
    dgpu.pm_revert(ctx(B3), lambda l: None)
    assert not (root / "etc/modprobe.d/surface-companion-dgpu.conf").exists()
    assert not (root / "etc/udev/rules.d/80-surface-companion-nvidia-pm.rules").exists()


def test_power_save_counts_other_peoples_setup_and_never_overwrites(root, monkeypatch):
    W(monkeypatch, root)
    put(root, "/etc/modprobe.d/dgpu.conf", "options nvidia_drm modeset=0\noptions nvidia NVreg_DynamicPowerManagement=0x02\n")
    put(root, "/etc/udev/rules.d/80-nvidia-pm.rules",
        'ACTION=="bind", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{power/control}="auto"\n')
    r = rows(ctx(B3))["dgpu-power-save"]
    assert r["status"] == "applied" and "dgpu.conf" in r["note"] and "80-nvidia-pm.rules" in r["note"]
    put(root, "/etc/udev/rules.d/80-surface-companion-nvidia-pm.rules", "# mine\n")
    with pytest.raises(RuntimeError, match="not overwriting"):
        dgpu.pm_apply(ctx(B3), lambda l: None)
    assert not (root / "etc/modprobe.d/surface-companion-dgpu.conf").exists()                 # rolled back


# ---------------------------------------------------------------- persistenced and the sleep hooks

def test_persistenced_with_no_install_section_counts_as_off_once_stopped(root, monkeypatch):
    """"static" units never start by themselves; treating that as on made the fix fail its own check."""
    w = W(monkeypatch, root)
    w.static = {"nvidia-persistenced.service"}
    put(root, "/usr/lib/systemd/system/nvidia-persistenced.service", "")
    assert rows(ctx())["nvidia-persistenced-off"]["status"] == "applied"
    w.active = {"nvidia-persistenced.service"}
    assert rows(ctx())["nvidia-persistenced-off"]["status"] == "available"


def test_persistenced_fix(root, monkeypatch):
    w = W(monkeypatch, root, enabled={"nvidia-persistenced.service"}, active={"nvidia-persistenced.service"})
    assert "nvidia-persistenced-off" not in rows(ctx())                                         # no unit file
    put(root, "/usr/lib/systemd/system/nvidia-persistenced.service", "")
    assert rows(ctx())["nvidia-persistenced-off"]["status"] == "available"
    dgpu.persistenced_apply(ctx(), lambda l: None)
    assert w.sh[-1] == ["systemctl", "disable", "--now", "nvidia-persistenced.service"]
    assert rows(ctx())["nvidia-persistenced-off"]["status"] == "applied"
    dgpu.persistenced_revert(ctx(), lambda l: None)
    assert w.sh[-1] == ["systemctl", "enable", "--now", "nvidia-persistenced.service"]
    assert rows(ctx())["nvidia-persistenced-off"]["status"] == "available"


def test_sleep_hooks_fix(root, monkeypatch):
    w = W(monkeypatch, root)
    assert "nvidia-sleep-hooks" not in rows(ctx())
    for u in dgpu.SLEEP_UNITS:
        put(root, f"/usr/lib/systemd/system/{u}", "")
    assert rows(ctx())["nvidia-sleep-hooks"]["status"] == "available"
    dgpu.sleep_hooks_apply(ctx(), lambda l: None)
    assert w.sh[-1] == ["systemctl", "enable", *dgpu.SLEEP_UNITS]
    assert rows(ctx())["nvidia-sleep-hooks"]["status"] == "applied"
    dgpu.sleep_hooks_revert(ctx(), lambda l: None)
    assert rows(ctx())["nvidia-sleep-hooks"]["status"] == "available"


# ---------------------------------------------------------------- detach guard

def dtx(root):
    put(root, "/usr/lib/systemd/system/surface-dtx-daemon.service", "")
    put(root, "/etc/surface-dtx/surface-dtx-daemon.conf", CONF)


def test_guard_takes_over_the_three_handlers_and_puts_them_back(root, monkeypatch):
    w = W(monkeypatch, root)
    assert "detach-gpu-guard" not in rows(ctx())                                                # no dtx daemon
    dtx(root)
    r = rows(ctx())["detach-gpu-guard"]
    assert r["level"] == "recommended" and "Not yet tried on a Surface Book" in r["summary"] and r["status"] == "available"
    dgpu.guard_apply(ctx(), lambda l: None)
    conf = (root / "etc/surface-dtx/surface-dtx-daemon.conf").read_text()
    assert conf.splitlines()[5] == 'exec = "./surface-companion-detach.sh"  # Surface Companion (was "./detach.sh")'
    assert conf.count('exec = "./surface-companion-attach.sh"  # Surface Companion (was "./attach.sh")') == 2
    for name, step in (("detach", "--dgpu-release"), ("attach", "--dgpu-restore")):
        script = root / f"etc/surface-dtx/surface-companion-{name}.sh"
        text = script.read_text()
        assert text.startswith("#!/bin/sh\n" + MARK) and f"surface-companiond {step}" in text
        assert script.stat().st_mode & 0o111
    assert ["systemctl", "try-restart", "surface-dtx-daemon.service"] in w.sh
    assert rows(ctx())["detach-gpu-guard"]["status"] == "applied"
    dgpu.guard_revert(ctx(), lambda l: None)
    assert (root / "etc/surface-dtx/surface-dtx-daemon.conf").read_text() == CONF.rstrip("\n") + "\n"
    assert not (root / "etc/surface-dtx/surface-companion-detach.sh").exists()
    assert not (root / "etc/surface-dtx/surface-companion-attach.sh").exists()


BETA3_GUARD = "#!/bin/sh\n" + MARK + "users=$(/usr/bin/surface-companiond --dgpu-users 2>/dev/null)\n"


def test_a_guard_set_up_by_an_earlier_version_is_brought_up_to_date(root, monkeypatch):
    W(monkeypatch, root)
    dtx(root)
    put(root, "/etc/surface-dtx/surface-dtx-daemon.conf",
        CONF.replace('"./detach.sh"', '"./surface-companion-detach.sh"  # Surface Companion (was "./detach.sh")'))
    put(root, "/etc/surface-dtx/surface-companion-detach.sh", BETA3_GUARD)
    r = rows(ctx())["detach-gpu-guard"]
    assert r["status"] == "available"
    st = dict(auto.blank(), applied=["detach-gpu-guard"])
    assert ("detach-gpu-guard", "repair") in [(x["id"], kind) for x, kind in auto.plan(fixes.evaluate(ctx()), st)]
    dgpu.guard_apply(ctx(), lambda l: None)
    assert "--dgpu-release" in (root / "etc/surface-dtx/surface-companion-detach.sh").read_text()
    conf = (root / "etc/surface-dtx/surface-dtx-daemon.conf").read_text()
    assert conf.count('exec = "./surface-companion-attach.sh"') == 2 and conf.count("surface-companion-detach.sh") == 1
    assert rows(ctx())["detach-gpu-guard"]["status"] == "applied"


def test_your_own_attach_handler_is_left_alone(root, monkeypatch):
    W(monkeypatch, root)
    dtx(root)
    put(root, "/etc/surface-dtx/surface-dtx-daemon.conf", CONF.replace('[handler.attach]\nexec = "./attach.sh"',
                                                                     '[handler.attach]\nexec = "/usr/local/bin/dock.sh"'))
    dgpu.guard_apply(ctx(), lambda l: None)
    conf = (root / "etc/surface-dtx/surface-dtx-daemon.conf").read_text()
    assert 'exec = "/usr/local/bin/dock.sh"' in conf and conf.count("surface-companion-attach.sh") == 1
    r = rows(ctx())["detach-gpu-guard"]
    assert r["status"] == "applied" and "dock.sh" in r["note"]


def test_guard_refuses_your_own_handler(root, monkeypatch):
    W(monkeypatch, root)
    dtx(root)
    put(root, "/etc/surface-dtx/surface-dtx-daemon.conf", CONF.replace('"./detach.sh"', '"/usr/local/bin/mine.sh"'))
    assert "mine.sh" in rows(ctx())["detach-gpu-guard"]["note"]
    with pytest.raises(RuntimeError, match="your own detach handler"):
        dgpu.guard_apply(ctx(), lambda l: None)
    assert not (root / "etc/surface-dtx/surface-companion-detach.sh").exists()


def test_guard_rolls_back_when_the_restart_fails(root, monkeypatch):
    W(monkeypatch, root)
    dtx(root)

    def boom(argv, log, timeout=300):
        raise RuntimeError("systemctl failed (1)")
    monkeypatch.setattr(dgpu, "sh", boom)
    with pytest.raises(RuntimeError, match="systemctl failed"):
        dgpu.guard_apply(ctx(), lambda l: None)
    assert (root / "etc/surface-dtx/surface-dtx-daemon.conf").read_text() == CONF.rstrip("\n") + "\n"
    assert not (root / "etc/surface-dtx/surface-companion-detach.sh").exists()


def run_script(tmp_path, stock_rc, gpu_rc, anyway=None):
    """Run the real handler script with a fake stock handler, a fake surface-companiond and a fake logger."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    d, bindir, log = tmp_path / "dtx", tmp_path / "bin", tmp_path / "log"
    d.mkdir()
    bindir.mkdir()
    (d / "detach.sh").write_text(f"#!/bin/sh\necho stock >> {log}\nexit {stock_rc}\n")
    (bindir / "logger").write_text(f'#!/bin/sh\nshift 2\necho "logged: $*" >> {log}\n')
    (tmp_path / "companiond").write_text(f"#!/bin/sh\necho \"companiond $1\" >> {log}\n"
                                         f"[ \"$1\" = --dgpu-release ] && exit {gpu_rc}\nexit 0\n")
    note = tmp_path / "detach-anyway"
    if anyway is not None:                                      # "Detach anyway" chosen this many seconds ago
        note.write_text("")
        os.utime(note, (time.time() - anyway, time.time() - anyway))
    body = dgpu.GUARD_BODY.replace("/usr/bin/surface-companiond", str(tmp_path / "companiond"))
    body = body.replace("/run/surface-companion/detach-anyway", str(note))
    (d / "guard.sh").write_text(body)
    for f in (d / "detach.sh", bindir / "logger", tmp_path / "companiond", d / "guard.sh"):
        f.chmod(0o755)
    env = {"PATH": f"{bindir}:/usr/bin:/bin"}
    r = subprocess.run([str(d / "guard.sh")], capture_output=True, text=True, env=env)
    return r.returncode, log.read_text() if log.exists() else ""


def test_handler_script_semantics(tmp_path):
    rc, log = run_script(tmp_path / "free", stock_rc=0, gpu_rc=0)
    assert rc == 0 and log.split("\n")[:2] == ["companiond --dgpu-release", "stock"] and "restore" not in log
    rc, log = run_script(tmp_path / "busy", stock_rc=0, gpu_rc=1)
    assert rc == 1 and "stock" not in log                                          # locked, before unmounting anything
    rc, log = run_script(tmp_path / "anyway", stock_rc=0, gpu_rc=1, anyway=2)
    assert rc == 0 and "stock" in log and "release" not in log                     # "Detach anyway", chosen in the app
    assert not (tmp_path / "anyway" / "detach-anyway").exists()                    # and used up
    rc, log = run_script(tmp_path / "old-note", stock_rc=0, gpu_rc=1, anyway=600)
    assert rc == 1 and "release" in log                                            # an old choice is not one
    rc, log = run_script(tmp_path / "stock-abort", stock_rc=1, gpu_rc=0)
    assert rc == 1 and "companiond --dgpu-restore" in log                          # no abort handler runs: put it back
    rc, log = run_script(tmp_path / "broken", stock_rc=0, gpu_rc=2)
    assert rc == 0 and "stock" in log                                              # the step itself broke: don't block


def test_return_script_brings_the_gpu_back_then_runs_the_stock_handler(tmp_path):
    log = tmp_path / "log"
    (tmp_path / "attach.sh").write_text(f"#!/bin/sh\necho stock >> {log}\n")
    (tmp_path / "companiond").write_text(f"#!/bin/sh\necho \"companiond $1\" >> {log}\nexit 1\n")
    (tmp_path / "return.sh").write_text(dgpu.RETURN_BODY.replace("/usr/bin/surface-companiond", str(tmp_path / "companiond")))
    for f in ("attach.sh", "companiond", "return.sh"):
        (tmp_path / f).chmod(0o755)
    r = subprocess.run([str(tmp_path / "return.sh")], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0 and log.read_text().split("\n")[:2] == ["companiond --dgpu-restore", "stock"]


def test_daemon_says_why_the_screen_stayed_locked(root, monkeypatch):
    from surface_companion import actionlog, watcher
    from surface_companion.daemon import service
    calls = []
    monkeypatch.setattr(planner, "active_session_users", lambda: [getpass.getuser()])
    monkeypatch.setattr(sysfs, "run", lambda argv, **k: calls.append(argv))
    monkeypatch.setattr(actionlog, "record", lambda *a: None)
    assert service.main(["--notify-detach-refused", "osk.main (pid 1718)"]) == 0
    assert len(calls) == 1 and calls[0][0] == "runuser" and "The screen stays locked" in calls[0]
    assert any("Close osk.main (pid 1718) first" in a for a in calls[0])


def test_daemon_dgpu_users_option_prints_and_sets_the_exit_code(root, monkeypatch, capsys):
    from surface_companion.daemon import service
    monkeypatch.setattr(book, "dgpu_users", lambda: [{"pid": 7, "comm": "game", "node": "/dev/dri/renderD129"}])
    with pytest.raises(SystemExit) as e:
        service.main(["--dgpu-users"])
    assert e.value.code == 1 and "game (pid 7)" in capsys.readouterr().out
    monkeypatch.setattr(book, "dgpu_users", lambda: [])
    with pytest.raises(SystemExit) as e:
        service.main(["--dgpu-users"])
    assert e.value.code == 0


# ---------------------------------------------------------------- Book page

def test_book_page_shows_the_offload_command_only_with_the_nvidia_driver(root, monkeypatch):
    from test_ui import _win, _base_state
    app, w, saved = _win(monkeypatch)
    page = w.pages["book"]
    page._app = app
    base = _base_state(device={"model": "Surface Book 2", "family": "book", "kernel": "k", "is_surface": True,
                               "has_dtx": True, "surface_kernel": True, "cpu_vendor": "intel"})
    for drv, shown in (("nvidia", True), ("nouveau", False), (None, False)):
        st = dict(base, book={"dtx": True, "mode": "laptop", "latch": "closed", "base_attached": True,
                              "dgpu": {"driver": drv, "power_state": "D0", "runtime_status": "active", "power_control": "auto"}})
        page.update_state(st)
        assert page.offload.isHidden() is (not shown), drv
    assert "__NV_PRIME_RENDER_OFFLOAD=1" in page.offload.text()
    w.close()
