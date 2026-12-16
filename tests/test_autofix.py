"""Background auto-apply and repair after updates."""
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import put
from surface_companion import actions, device, sysfs
from surface_companion.fixes import auto
from surface_companion.fixes.base import Ctx
from surface_companion.pkg import distro as dist

REPO = Path(__file__).resolve().parents[1]


def row(fid, level="recommended", status="available", scope="system", reboot=False, choices=(), applicable=True):
    return {"id": fid, "title": fid.title(), "level": level, "status": status, "scope": scope, "reboot": reboot,
            "applicable": applicable, "choices": list(choices)}


class FakeFix:
    def __init__(self, fid, fail=0, seen=None):
        self.id, self.fail, self.seen = fid, fail, seen if seen is not None else []

    def apply(self, ctx, log):
        self.seen.append((self.id, dict(ctx.options)))
        if self.fail:
            self.fail -= 1
            raise RuntimeError("boom")


def harness(rows, fails=None, clash=None):
    seen, fixes = [], {}
    for r in rows:
        fixes[r["id"]] = FakeFix(r["id"], (fails or {}).get(r["id"], 0), seen)
    return dict(evaluate=lambda ctx: rows, get=lambda fid: fixes[fid],
                conflict_for=lambda fid, ctx: (clash or {}).get(fid, "")), seen


def ctx():
    return Ctx(device.Device(model="Surface Book 2", family="book"), dist.Distro(id="ubuntu", family="debian"))


def path():
    return auto.system_state_path()


# ---------------------------------------------------------------- what gets applied

def test_plan_applies_recommended_and_kept_fixes_never_advisories_declined_or_held():
    st = auto.blank()
    st["keep"], st["declined"], st["failures"] = ["opt-kept"], ["rec-undone"], {"rec-held": 2}
    rows = [row("rec"), row("opt", "optional"), row("opt-kept", "optional"), row("adv", "advisory"),
            row("rec-undone"), row("rec-held"), row("rec-done", status="applied"), row("rec-clash", status="conflict"),
            row("rec-unknown", status="unknown"), row("rec-manual", applicable=False)]
    assert [(r["id"], k) for r, k in auto.plan(rows, st)] == [("rec", "apply"), ("opt-kept", "apply")]


def test_plan_repairs_what_it_applied_before_even_if_no_longer_recommended():
    st = auto.blank()
    st["applied"] = ["old-opt"]
    assert [(r["id"], k) for r, k in auto.plan([row("old-opt", "optional")], st)] == [("old-opt", "repair")]


def test_fixes_that_need_a_choice_wait_for_a_person_unless_there_is_one_choice_or_a_saved_one():
    st = auto.blank()
    two = [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]
    assert auto.plan([row("cam", choices=two)], st) == []
    assert len(auto.plan([row("cam", choices=two[:1])], st)) == 1
    st["options"]["cam"] = {"choice": "b"}
    assert len(auto.plan([row("cam", choices=two)], st)) == 1


def test_run_applies_records_history_and_flags_restart(root):
    put(root, "/proc/sys/kernel/random/boot_id", "boot-1\n")
    kw, seen = harness([row("rec", reboot=True), row("adv", "advisory")])
    ev = auto.run(ctx(), "system", path(), lambda l: None, **kw)
    assert [(e["id"], e["event"], e["msg"]) for e in ev] == [("rec", "applied", "Restart to finish.")]
    assert seen == [("rec", {})]
    st = auto.load(path())
    assert st["applied"] == ["rec"] and st["restart"] == ["rec"] and st["history"][-1]["event"] == "applied"
    put(root, "/proc/sys/kernel/random/boot_id", "boot-2\n")                       # restarted
    assert auto.load(path())["restart"] == []


def test_run_only_touches_its_own_scope_and_does_nothing_when_switched_off(root):
    kw, seen = harness([row("sys"), row("usr", scope="user")])
    auto.run(ctx(), "user", path(), lambda l: None, **kw)
    assert seen == [("usr", {})]
    auto.set_enabled(path(), False)
    kw, seen = harness([row("sys")])
    assert auto.run(ctx(), "system", path(), lambda l: None, **kw) == [] and seen == []


def test_a_fix_that_fails_twice_is_held_and_retry_clears_it(root):
    kw, seen = harness([row("bad")], fails={"bad": 5})
    e1 = auto.run(ctx(), "system", path(), lambda l: None, **kw)
    e2 = auto.run(ctx(), "system", path(), lambda l: None, **kw)
    e3 = auto.run(ctx(), "system", path(), lambda l: None, **kw)
    assert [e["event"] for e in e1 + e2] == ["failed", "held"] and e3 == [] and len(seen) == 2
    assert auto.summary(path())["held"] == ["bad"] and "boom" in e2[0]["msg"]
    auto.clear_failure(path(), "bad")
    auto.run(ctx(), "system", path(), lambda l: None, **kw)
    assert len(seen) == 3


def test_one_failure_does_not_stop_the_rest_and_a_success_resets_the_count(root):
    kw, seen = harness([row("bad"), row("good")], fails={"bad": 1})
    ev = auto.run(ctx(), "system", path(), lambda l: None, **kw)
    assert [e["event"] for e in ev] == ["failed", "applied"]
    auto.run(ctx(), "system", path(), lambda l: None, **kw)
    assert auto.load(path())["failures"] == {} and "bad" in auto.load(path())["applied"]


def test_a_fix_excluded_by_one_applied_earlier_in_the_same_run_is_skipped(root):
    kw, seen = harness([row("one"), row("two")], clash={"two": "Conflicts with One"})
    auto.run(ctx(), "system", path(), lambda l: None, **kw)
    assert seen == [("one", {})]


def test_saved_choice_is_passed_to_the_fix_and_cleared_afterwards(root):
    auto.record_manual_apply(path(), "cam", {"choice": "b"})
    rows = [row("cam", "optional", choices=[{"id": "a", "label": "A"}, {"id": "b", "label": "B"}])]
    kw, seen = harness(rows)
    c = ctx()
    auto.run(c, "system", path(), lambda l: None, **kw)
    assert seen == [("cam", {"choice": "b"})] and c.options == {}


# ---------------------------------------------------------------- undo is respected

def test_undo_by_hand_is_never_put_back_until_applied_by_hand_again(root):
    auto.record_manual_apply(path(), "rec")
    auto.record_manual_revert(path(), "rec")
    kw, seen = harness([row("rec")])
    auto.run(ctx(), "system", path(), lambda l: None, **kw)
    assert seen == []
    auto.record_manual_apply(path(), "rec")
    st = auto.load(path())
    assert st["declined"] == [] and st["applied"] == ["rec"]


def test_keep_applied_and_unticking_it(root):
    auto.set_keep(path(), "opt", True)
    kw, seen = harness([row("opt", "optional")])
    auto.run(ctx(), "system", path(), lambda l: None, **kw)
    assert seen == [("opt", {})]
    auto.set_keep(path(), "opt", False)
    assert auto.load(path())["keep"] == []


def test_state_file_survives_garbage(root):
    path().parent.mkdir(parents=True, exist_ok=True)
    path().write_text('{"enabled": "yes", "keep": "x", "applied": ["a"]}')
    st = auto.load(path())
    assert st["enabled"] is True and st["keep"] == [] and st["applied"] == ["a"]
    path().write_text("not json")
    assert auto.load(path()) == auto.blank()


# ---------------------------------------------------------------- every user, including new ones

def test_per_user_run_follows_the_system_switch_and_the_administrators_picks(root):
    kw, seen = harness([row("gnome", "optional", scope="user")])
    auto.run_user(ctx(), lambda l: None, **kw)
    assert seen == []                                                                # optional, not kept
    auto.set_keep(path(), "gnome", True)
    auto.run_user(ctx(), lambda l: None, **kw)
    assert seen == [("gnome", {})] and auto.load(auto.user_state_path())["applied"] == ["gnome"]
    assert auto.user_state_path() != path()


def test_a_user_who_undid_a_kept_fix_keeps_it_off_and_others_still_get_it(root, monkeypatch, tmp_path):
    auto.set_keep(path(), "gnome", True)
    auto.record_manual_revert(auto.user_state_path(), "gnome")                     # this user said no
    kw, seen = harness([row("gnome", "optional", scope="user")])
    auto.run_user(ctx(), lambda l: None, **kw)
    assert seen == []
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "newuser"))                 # an account made later
    auto.run_user(ctx(), lambda l: None, **kw)
    assert seen == [("gnome", {})]
    auto.set_enabled(path(), False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "third"))
    auto.run_user(ctx(), lambda l: None, **kw)
    assert len(seen) == 1


# ---------------------------------------------------------------- locks

def test_only_one_fix_run_at_a_time():
    with auto.lock():
        with pytest.raises(RuntimeError, match="Another fix"):
            with auto.lock(timeout=0):
                pass
    with auto.lock(timeout=0):
        pass


def test_package_manager_busy_sees_pacman_and_a_held_dpkg_lock(root):
    assert auto.package_manager_busy() is False
    put(root, "/var/lib/pacman/db.lck", "")
    assert auto.package_manager_busy() is True
    (root / "var/lib/pacman/db.lck").unlink()
    lockf = put(root, "/var/lib/dpkg/lock-frontend", "")
    holder = subprocess.Popen([sys.executable, "-c",
                               "import fcntl,sys,time;f=open(sys.argv[1],'r+');fcntl.lockf(f,fcntl.LOCK_EX);"
                               "print('held',flush=True);time.sleep(30)", str(lockf)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        assert auto.package_manager_busy() is True
    finally:
        holder.kill()
        holder.wait()
    assert auto.package_manager_busy() is False


def test_wait_for_package_manager_waits_then_gives_up_after_the_timeout(monkeypatch):
    real = auto.wait_for_package_manager.real
    busy = [True, True, False]
    monkeypatch.setattr(auto, "package_manager_busy", lambda: busy.pop(0))
    slept = []
    assert real(timeout=60, poll=5, sleep=slept.append) is True and slept == [5, 5]
    monkeypatch.setattr(auto, "package_manager_busy", lambda: True)
    assert real(timeout=0, poll=0, sleep=slept.append) is False


# ---------------------------------------------------------------- service actions

def acts(root):
    return actions.build(actions.Settings(path=root / "s.json"))


def test_actions_permissions():
    a = actions.build(actions.Settings(path=Path("/dev/null")))
    assert a["get_autofix"].polkit == actions.POLKIT_READ
    for k in ("set_autofix", "set_fix_keep", "retry_fix", "run_autofix"):
        assert a[k].polkit == actions.POLKIT_ADMIN, k
    assert a["run_autofix"].job


def test_manual_apply_and_undo_through_the_service_are_recorded(root, monkeypatch):
    from surface_companion import fixes
    from surface_companion.fixes.base import Fix
    done = []
    f = Fix("t-fix", "T", "s", "c", "u", "recommended", applies=lambda c: True, detect=lambda c: "applied" if done else "available",
            apply=lambda c, l: done.append("apply"), revert=lambda c, l: done.append("revert"))
    monkeypatch.setattr(fixes, "get", lambda fid: f)
    monkeypatch.setattr(fixes, "conflict_for", lambda fid, c: "")
    monkeypatch.setattr(actions, "_ctx", ctx)
    a = acts(root)
    a["apply_fix"].fn({"id": "t-fix"}, lambda l: None)
    assert auto.load(path())["applied"] == ["t-fix"]
    a["revert_fix"].fn({"id": "t-fix"}, lambda l: None)
    st = auto.load(path())
    assert st["applied"] == [] and st["declined"] == ["t-fix"] and done == ["apply", "revert"]


def test_keep_rejects_advisories_and_summary_reports_state(root, monkeypatch):
    a = acts(root)
    with pytest.raises(ValueError, match="Only fixes"):
        a["set_fix_keep"].fn({"id": "book-detach-gpu", "keep": True})
    a["set_fix_keep"].fn({"id": "wifi-powersave", "keep": True})
    a["set_autofix"].fn({"enabled": False})
    s = a["get_autofix"].fn({})
    assert s["keep"] == ["wifi-powersave"] and s["enabled"] is False


def test_background_job_restores_settings_then_runs_fixes_and_respects_the_switch(root, monkeypatch):
    calls = []
    s = actions.Settings(path=root / "s.json")
    monkeypatch.setattr(s, "reapply", lambda: calls.append("reapply") or [])
    monkeypatch.setattr(auto, "run", lambda c, scope, p, log, **k: calls.append(scope) or [{"id": "x"}])
    monkeypatch.setattr(actions, "_ctx", ctx)
    assert actions.run_background(s, "test", lambda l: None) == [{"id": "x"}]
    assert calls == ["reapply", "system"]
    monkeypatch.setattr(auto, "wait_for_package_manager", lambda *a, **k: False)
    assert actions.run_background(s, "test", lambda l: None) == []
    auto.set_enabled(path(), False)
    monkeypatch.setattr(auto, "wait_for_package_manager", lambda *a, **k: True)
    calls.clear()
    assert actions.run_background(s, "test", lambda l: None) == [] and calls == []


def test_daemon_repair_mode_runs_once_and_exits(monkeypatch):
    from surface_companion.daemon import service
    seen = []
    monkeypatch.setattr(actions, "run_background", lambda settings, reason, log=None: seen.append(reason))
    monkeypatch.setattr(actions, "Settings", lambda: object())
    service.main(["--repair"])
    assert seen == ["after update"]


# ---------------------------------------------------------------- hooks and packaging

def test_package_manager_hooks_only_start_the_repair_unit_without_waiting():
    apt = (REPO / "data/hooks/apt-80surface-companion").read_text()
    pac = (REPO / "data/hooks/pacman-surface-companion.hook").read_text()
    ki = REPO / "data/hooks/kernel-install-95-surface-companion.install"
    for text in (apt, pac, ki.read_text()):
        assert "systemctl start --no-block surface-companion-repair.service" in text and "Managed by Surface Companion" in text
    assert "DPkg::Post-Invoke" in apt and "|| true" in apt
    assert "When = PostTransaction" in pac
    assert subprocess.run(["sh", str(ki), "remove", "6.0"]).returncode == 0                    # never fails removal
    unit = (REPO / "data/surface-companion-repair.service").read_text()
    assert "Type=oneshot" in unit and "ExecStart=/usr/bin/surface-companiond --repair" in unit and "[Install]" not in unit


def test_installers_ship_and_remove_the_hooks():
    deb = (REPO / "packaging/build-deb.sh").read_text()
    inst = (REPO / "install.sh").read_text()
    assert "etc/apt/apt.conf.d/80surface-companion" in deb and "surface-companion-repair.service" in deb
    for p in ("/etc/apt/apt.conf.d/80surface-companion", "/etc/pacman.d/hooks/surface-companion.hook",
              "/etc/kernel/install.d/95-surface-companion.install", "/usr/lib/systemd/system/surface-companion-repair.service"):
        assert inst.count(p) >= 2, p                                                             # installed and removed


# ---------------------------------------------------------------- UI

def _fx(fid, level="optional", status="available"):
    return {"id": fid, "title": fid.title(), "summary": "s", "category": "c", "source": "u", "level": level,
            "status": status, "scope": "system", "reboot": False, "revertable": True, "steps": "", "applicable": True,
            "note": "", "choices": []}


def test_fixes_page_shows_the_switch_held_fixes_restart_and_keep_boxes(root, monkeypatch):
    from PyQt6.QtWidgets import QCheckBox
    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    page = w.pages["fixes"]
    page._app = app
    calls = []
    page.b.call = lambda action, args=None, ok=None, err=None: calls.append((action, args))
    w.set_advanced(True)
    page.render([_fx("opt"), _fx("rec", "recommended")])
    page._got_auto({"enabled": True, "restart": ["rec"], "held": ["opt"], "keep": ["opt"], "declined": [],
                    "history": [{"t": 1, "id": "opt", "title": "Opt", "event": "held", "msg": "boom"}]})
    assert page.auto_on.isChecked() and not page.auto_restart.isHidden() and "Rec" in page.auto_restart.text()
    assert page.auto_held.count() == 1 and "boom" in page.auto_held.itemAt(0).widget().desc.text()
    cards = [page.list.itemAt(i).widget() for i in range(page.list.count())]                    # not ones awaiting deletion
    live = [b for c in cards for b in c.findChildren(QCheckBox) if b.text() == "Keep applied"]
    assert len(live) == 1 and live[0].isChecked()                                                # optional only
    live[0].setChecked(False)
    assert ("set_fix_keep", {"id": "opt", "keep": False}) in calls
    page.auto_on.click()
    assert ("set_autofix", {"enabled": False}) in calls
    w.close()


def test_main_window_notifies_new_events_but_not_old_history(root, monkeypatch):
    from test_ui import _win
    from surface_companion.ui import prefs
    app, w, saved = _win(monkeypatch)
    w._app = app
    store = {}
    monkeypatch.setattr(prefs, "get", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(prefs, "put", lambda k, v: store.__setitem__(k, v))
    shown = []
    monkeypatch.setattr(w, "notify", lambda t, m: shown.append((t, m)))
    old = {"t": 10, "id": "a", "title": "Old", "event": "applied", "msg": ""}
    w._got_autofix({"history": [old]})
    assert shown == [] and store["autofix_seen"] >= 10
    later = store["autofix_seen"] + 5
    w._got_autofix({"history": [old, {"t": later, "id": "b", "title": "Wake fix", "event": "repaired",
                                      "msg": "Restart to finish."}]})
    assert shown == [("Fixes applied automatically", "Wake fix. Restart to finish.")]
    w._got_autofix({"history": [old, {"t": later + 1, "id": "c", "title": "Cam", "event": "held", "msg": "no"}]})
    assert shown[-1][0] == "A fix could not be applied" and "Cam: no" in shown[-1][1]
    w.close()
