"""The first start from the Set up button onwards: running the steps, waiting for a restart or the Secure Boot key,
carrying on afterwards, and ending with what works. The background service is scripted."""
import os
import pytest

from surface_companion.fixes.base import WAITING_PREFIX
from surface_companion.ui import guided, prefs, welcome

from test_ui import _app, _pump

DEVICE = {"model": "Surface Laptop 3", "family": "laptop", "is_surface": True, "kernel": "7", "surface_kernel": True}


class Service:
    """Answers calls at once. `jobs` maps an action (or a fix id) to the (ok, message) its job ends with."""
    def __init__(self, jobs=None, checks=None):
        self.jobs, self.calls, self.checks = jobs or {}, [], checks or {}

    def call(self, action, args=None, ok=None, err=None):
        args = args or {}
        self.calls.append((action, args))
        if action == "run_test":
            status = self.checks.get(args["id"], "ok")
            ok and ok({"id": args["id"], "title": args["id"], "status": status, "detail": f"{args['id']}: {status}",
                       "hint": "", "goto": None})
        elif action == "get_state":
            ok and ok({"device": DEVICE})
        elif action == "plan_install":
            ok and ok({"blockers": [], "notes": ["At the next start-up choose Enroll MOK."], "steps": [], "reboot": True})
        elif action in ("install", "apply_fix", "setup_repo", "apply_updates"):
            ok and ok({"job": args.get("id") or action})
        else:
            ok and ok({})

    def track(self, job, on_line, on_done):
        result = self.jobs.get(job, (True, "done"))
        on_line("working on " + job)
        if isinstance(result, list):                       # one result per run, then success
            result = result.pop(0) if result else (True, "done")
        on_done(*result)


@pytest.fixture
def world(monkeypatch, root):
    saved = {}
    monkeypatch.setattr(prefs, "get", lambda k, d=None: saved.get(k, d))
    monkeypatch.setattr(prefs, "put", lambda k, v: saved.__setitem__(k, v))
    boot = ["boot-1"]
    monkeypatch.setattr(welcome, "boot_id", lambda: boot[0])
    monkeypatch.setattr(welcome, "confirm", lambda *a, **k: True)
    return saved, boot


def window(service, nvidia="done"):
    from PyQt6.QtWidgets import QWidget

    class Win(QWidget):
        backend = service

        def install_nvidia(self, on_done=None):
            on_done(nvidia, "")

        def toast(self, m):
            pass
    return Win()


def fix(fid, **kw):
    return {"id": "fix-" + fid, "title": fid, "why": "w", "group": "Power", "action": "apply_fix", "args": {"id": fid}, **kw}


def software():
    return [{"id": "install", "title": "Install the kernel", "why": "w", "group": "Surface software", "action": "install",
             "args": {"ids": ["kernel"], "accept_unsupported": False}, "reboot": True},
            {"id": "nvidia", "title": "NVIDIA driver", "why": "w", "group": "Surface software", "action": "nvidia",
             "args": {}}]


def run_to_the_end(app, dlg, items):
    dlg.summary = {"dev": DEVICE}
    dlg._start_install(items)
    for _ in range(200):
        _pump(app, 0.02)
        if dlg.stack.currentIndex() == dlg.FINISH and dlg.next_btn.isEnabled():
            return
    raise AssertionError("setup never finished")


def texts(widget):
    from PyQt6.QtWidgets import QLabel
    return " | ".join(lb.text() for lb in widget.findChildren(QLabel))


def test_with_nothing_to_restart_for_it_goes_straight_to_the_proof(world):
    saved, _ = world
    app = _app()
    svc = Service(checks={"touch": "fail"})
    dlg = welcome.WelcomeWizard(window(svc))
    run_to_the_end(app, dlg, [fix("zram-swap")])
    assert ("finish_setup", {}) in svc.calls and saved.get("firstrun_done") is True
    assert not dlg.restarting and dlg.next_btn.text() == "Finish" and not saved.get(welcome.RESUME_PREF)
    assert "need" in dlg.finish_title.text() and "touch: fail" in texts(dlg.stack.widget(dlg.FINISH))


def test_everything_passing_says_so(world):
    app = _app()
    dlg = welcome.WelcomeWizard(window(Service()))
    run_to_the_end(app, dlg, [fix("zram-swap")])
    assert dlg.finish_title.text() == "Everything that was checked works"


def test_a_failed_step_is_listed_and_the_software_after_it_is_skipped(world):
    app = _app()
    svc = Service(jobs={"install": (False, "apt failed (100): no network")})
    dlg = welcome.WelcomeWizard(window(svc))
    run_to_the_end(app, dlg, software() + [fix("zram-swap")])
    by = {it["id"]: status for it, status, _ in dlg.results}
    assert by == {"install": "failed", "fix-zram-swap": "done", "nvidia": "skipped"}
    assert "Setup steps that failed" in texts(dlg.stack.widget(dlg.FINISH))


def test_a_step_waiting_for_the_key_asks_for_a_restart_and_carries_on_after_it(world):
    saved, boot = world
    app = _app()
    svc = Service(jobs={"pl4-current-limit-module": [(False, WAITING_PREFIX + "Restart and enrol the key.")]})
    dlg = welcome.WelcomeWizard(window(svc))
    run_to_the_end(app, dlg, [fix("pl4-current-limit-module"), fix("zram-swap")])
    assert dlg.restarting and dlg.next_btn.text() == "Restart now" and not dlg.later_btn.isHidden()
    assert texts(dlg.stack.widget(dlg.FINISH)).count("Restart and enrol the key.") == 1
    resume = welcome.load_resume()
    assert resume["boot"] == "boot-1" and {s["id"]: s["status"] for s in resume["steps"]} == {
        "fix-pl4-current-limit-module": "needs_you", "fix-zram-swap": "done"}

    boot[0] = "boot-2"                                                     # the restart happened
    svc.calls.clear()
    again = welcome.WelcomeWizard(window(svc), resume=welcome.load_resume())
    for _ in range(200):
        _pump(app, 0.02)
        if again.stack.currentIndex() == again.FINISH and again.next_btn.isEnabled():
            break
    assert [a["id"] for x, a in svc.calls if x == "apply_fix"] == ["pl4-current-limit-module"]   # only what waited
    assert not again.restarting and not welcome.load_resume() and saved.get("firstrun_done") is True
    assert {it["id"] for it, _, _ in again.results} == {"fix-pl4-current-limit-module", "fix-zram-swap"}


def test_an_install_needs_a_restart_and_shows_the_key_screen_note(world):
    app = _app()
    dlg = welcome.WelcomeWizard(window(Service(), nvidia="terminal"))
    run_to_the_end(app, dlg, software())
    assert dlg.restarting
    page = texts(dlg.stack.widget(dlg.FINISH))
    assert "In a terminal" in page and "Enroll MOK" not in page          # Secure Boot state unknown: no blue screen promised


def test_the_blue_key_screen_is_explained_after_installing_the_secure_boot_key(world):
    app = _app()
    dlg = welcome.WelcomeWizard(window(Service()))
    dlg.summary = {"dev": DEVICE, "system": {"secure_boot": "enabled"}}
    items = software()[:1]
    items[0]["args"]["ids"] = ["kernel", "secureboot"]
    dlg._start_install(items)
    for _ in range(100):
        _pump(app, 0.02)
        if dlg.restarting:
            break
    assert "Enroll MOK" in texts(dlg.stack.widget(dlg.FINISH))


def test_after_a_restart_with_nothing_waiting_it_only_checks(world):
    app = _app()
    svc = Service()
    welcome.save_resume({"boot": "boot-0", "tries": 0, "steps": [{"id": "install", "title": "Install", "action": "install",
                                                                  "status": "done", "msg": ""}]})
    dlg = welcome.WelcomeWizard(window(svc), resume=welcome.load_resume())
    for _ in range(200):
        _pump(app, 0.02)
        if dlg.next_btn.isEnabled():
            break
    assert not any(a in ("install", "apply_fix") for a, _ in svc.calls) and not welcome.load_resume()
    assert dlg.finish_title.text() == "Everything that was checked works"


def test_the_busy_service_is_waited_for(world, monkeypatch):
    app = _app()
    from PyQt6.QtCore import QTimer
    real = QTimer.singleShot
    monkeypatch.setattr(welcome.QTimer, "singleShot", lambda ms, fn: real(0, fn))
    svc = Service(jobs={"zram-swap": [(False, welcome.BUSY), (True, "done")]})
    dlg = welcome.WelcomeWizard(window(svc))
    run_to_the_end(app, dlg, [fix("zram-swap")])
    assert [status for _, status, _ in dlg.results] == ["done"]


def test_hot_fixes_are_left_out_unless_agreed(world, monkeypatch):
    app = _app()
    monkeypatch.setattr(welcome, "confirm", lambda *a, **k: False)
    svc = Service()
    dlg = welcome.WelcomeWizard(window(svc))
    dlg.summary = {"dev": DEVICE}
    items = [fix("pl4-current-limit", heat=True), fix("zram-swap")]
    dlg.checks = [(type("P", (), {"isChecked": lambda self: True})(), it) for it in items]
    dlg._run_selected()
    for _ in range(100):
        _pump(app, 0.02)
        if dlg.next_btn.isEnabled() and dlg.stack.currentIndex() == dlg.FINISH:
            break
    assert [a["id"] for x, a in svc.calls if x == "apply_fix"] == ["zram-swap"]


def test_closing_early_asks_again_after_a_restart_but_not_for_ever(world):
    saved, boot = world
    app = _app()  # noqa: F841
    for n in range(welcome.MAX_ASKS):
        assert not welcome.snoozed()
        welcome.WelcomeWizard(window(Service())).reject()
        assert welcome.snoozed() and not saved.get("firstrun_done")
        boot[0] = f"boot-{n + 2}"
    assert welcome.snoozed()                                              # three times is enough


def test_the_check_with_me_button_saves_answers_and_updates_the_summary(world, monkeypatch):
    app = _app()
    dlg = welcome.WelcomeWizard(window(Service()))
    run_to_the_end(app, dlg, [fix("zram-swap")])
    monkeypatch.setattr(guided.GuidedCheck, "exec", lambda self: self._answer(False) or 0)
    dlg.guided_btn.click()
    assert guided.load_answers("Surface Laptop 3") == {"keyboard": False}
    assert "need" in dlg.finish_title.text()


def test_closing_the_window_stops_the_steps_that_have_not_started(world):
    app = _app()

    class Slow(Service):
        def track(self, job, on_line, on_done):
            self.pending = on_done
    svc = Slow()
    dlg = welcome.WelcomeWizard(window(svc))
    dlg.summary = {"dev": DEVICE}
    dlg._start_install([fix("one"), fix("two")])
    dlg.reject()                                            # "Close anyway" is agreed by the fixture
    svc.pending(True, "done")                               # the step already running finishes later
    _pump(app, 0.1)
    assert [a["id"] for x, a in svc.calls if x == "apply_fix"] == ["one"]


def test_the_app_is_not_one_of_the_updates_setup_installs():
    items = welcome.setup_items(welcome.summarize({
        "state": {"device": DEVICE}, "kernel": {"repo": True}, "fixes": [],
        "software": {"distro": {"family": "debian", "name": "Ubuntu"}, "system": {"repo": True}, "components": [],
                     "assessment": {"level": "supported", "reasons": []}},
        "updates": {"updates": [{"name": "surface-companion"}, {"name": "iptsd"}], "warnings": []}}))
    update = [it for it in items if it["id"] == "update"]
    assert update and update[0]["args"]["pkgs"] == ["iptsd"]


def test_only_an_install_that_needs_it_asks_for_a_restart():
    def install(component):
        summary = welcome.summarize({
            "state": {"device": DEVICE}, "fixes": [],
            "kernel": {"repo": True, "installed": "7", "running": "7", "running_is_surface": True},
            "software": {"distro": {"family": "debian", "name": "Ubuntu"}, "system": {"repo": True},
                         "assessment": {"level": "supported", "reasons": []}, "components": [component]},
            "updates": {"updates": [], "warnings": []}})
        item = welcome.setup_items(summary)[0]
        return welcome.restart_needed([(item, "done", "")])
    base = {"title": "x", "installable": True, "installed": None}
    assert not install({**base, "id": "libwacom", "reboot": False})
    assert install({**base, "id": "dtx", "reboot": True})


def test_a_sleep_test_that_never_woke_is_mentioned_once(world, monkeypatch):
    saved, _ = world
    from surface_companion.ui.main import MainWindow
    app = _app()  # noqa: F841
    told = []

    class Win:
        backend = type("B", (), {"call": lambda self, a, args=None, ok=None, err=None: ok({"state": "no-wake", "t": 5.5})})()

        def notify(self, title, text):
            told.append(title)
    MainWindow.tell_about_sleep_test(Win())
    MainWindow.tell_about_sleep_test(Win())
    assert told == ["The sleep test did not wake up"] and saved["sleeptest_told"] == "5.5"


def test_after_enough_restarts_it_says_setup_is_unfinished_once_and_stops(world):
    saved, boot = world
    from surface_companion.ui.main import MainWindow
    app = _app()  # noqa: F841
    told, opened = [], []
    win = type("W", (), {"notify": lambda self, t, x: told.append(t), "run_welcome": lambda self, r=None: opened.append(r)})()
    welcome.save_resume({"boot": "boot-0", "tries": welcome.MAX_ASKS, "steps": []})
    MainWindow.maybe_first_run(win)
    MainWindow.maybe_first_run(win)
    assert told == ["Setup isn't finished"] and not opened and not welcome.load_resume() and saved["firstrun_done"] is True


def test_enter_carries_on_and_never_skips_setup(world):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
    saved, _ = world
    app = _app()
    dlg = welcome.WelcomeWizard(window(Service()))
    dlg.show()
    _pump(app, 0.05)
    assert dlg.next_btn.isDefault() and not dlg.skip_btn.autoDefault()
    QTest.keyClick(QApplication.focusWidget() or dlg, Qt.Key.Key_Return)
    assert dlg.isVisible() and dlg.stack.currentIndex() == dlg.SCAN and not saved.get("firstrun_done")
    dlg.closed = True
    dlg.hide()


def test_the_restart_page_needs_a_deliberate_click(world):
    app = _app()
    dlg = welcome.WelcomeWizard(window(Service(), nvidia="terminal"))
    run_to_the_end(app, dlg, software())
    assert dlg.restarting and not dlg.next_btn.isDefault() and not dlg.next_btn.autoDefault()
    assert not dlg.later_btn.autoDefault()


def test_setup_leaves_out_what_it_does_itself_from_a_waiting_message(world):
    from surface_companion.fixes import pl4
    app = _app()
    svc = Service(jobs={"pl4-current-limit-module": [(False, WAITING_PREFIX + pl4.NEEDS_RESTART)]})
    dlg = welcome.WelcomeWizard(window(svc))
    run_to_the_end(app, dlg, [fix("pl4-current-limit-module")])
    page = texts(dlg.stack.widget(dlg.FINISH))
    assert "Enroll MOK" in page and "apply this fix again" not in page


def test_when_the_service_is_not_running_the_other_steps_are_not_tried(world):
    from surface_companion.ui.backend import NOT_RUNNING

    class Dead(Service):
        def call(self, action, args=None, ok=None, err=None):
            if action == "apply_fix":
                self.calls.append((action, args))
                return err(NOT_RUNNING + ", so changes can't be made.")
            return super().call(action, args, ok, err)
    app = _app()
    svc = Dead()
    dlg = welcome.WelcomeWizard(window(svc))
    run_to_the_end(app, dlg, [fix("a"), fix("b"), fix("c")])
    assert [status for _, status, _ in dlg.results] == ["failed", "skipped", "skipped"]
    assert len([1 for name, _ in svc.calls if name == "apply_fix"]) == 1


def test_an_installer_that_cannot_start_does_not_leave_setup_waiting(world, monkeypatch):
    from surface_companion.pkg import community
    from surface_companion.ui import main

    def broken(*a, **k):
        raise OSError("no terminal here")
    monkeypatch.setattr(community, "terminal_command", broken)
    monkeypatch.setattr(main, "confirm_risk", lambda *a, **k: True)
    monkeypatch.setattr(main, "confirm", lambda *a, **k: True)
    plan = {"plan": {"blockers": [], "interactive": True, "steps": [], "reasons": [], "warnings": [], "notes": []},
            "gpu": True}
    win = type("W", (), {"backend": type("B", (), {"call": lambda self, a, args=None, ok=None, err=None: ok(plan)})(),
                         "toast": lambda self, m: None})()
    got = []
    main.MainWindow.install_nvidia(win, lambda status, msg: got.append(status))
    assert got == ["failed"]


class _Bus:
    def __init__(self, registered):
        self.registered = registered

    def interface(self):
        outer = self

        class I:
            def isServiceRegistered(self, name):
                return type("R", (), {"value": lambda s: outer.registered})()
        return I()


@pytest.mark.parametrize("registered", [True, False])
def test_a_job_whose_service_is_gone_is_reported_not_waited_for(registered):
    from surface_companion.ui.backend import SERVICE_GONE, Backend
    _app()
    got = []
    backend = type("B", (), {"_buffer": {}, "_tracked": {}, "bus": _Bus(registered),
                             "_service_gone": Backend._service_gone, "track": Backend.track})()
    backend.track("job1", lambda line: None, lambda ok, msg: got.append((ok, msg)))
    assert got == ([] if registered else [(False, SERVICE_GONE)])
    if registered:
        backend._service_gone()
        assert got == [(False, SERVICE_GONE)] and not backend._tracked


@pytest.mark.parametrize("running, hidden, expect_show", [(True, False, True), (True, True, False), (False, False, None)])
def test_a_second_launch_hands_over_to_the_first(running, hidden, expect_show, monkeypatch):
    from PyQt6.QtDBus import QDBusMessage

    from surface_companion.ui import app as launcher
    sent = []

    class Bus:
        def isConnected(self):
            return True

        def interface(self):
            pid = type("R", (), {"isValid": lambda s: running, "value": lambda s: 1})
            return type("I", (), {"servicePid": lambda s, name: pid()})()

        def call(self, msg, *a):
            sent.append((msg.member(), msg.arguments()))
            return QDBusMessage()
    monkeypatch.delenv("XDG_ACTIVATION_TOKEN", raising=False)
    assert launcher.hand_over(Bus(), "test", False, hidden) is running
    assert sent == ([("Show", ["test", False])] if expect_show else [])
    if expect_show:             # a launcher's permission to take focus goes first, and the running copy keeps it
        sent.clear()
        monkeypatch.setenv("XDG_ACTIVATION_TOKEN", "token-1")
        launcher.hand_over(Bus(), "test", False, hidden)
        assert [name for name, _ in sent] == ["SetActivationToken", "Show"] and sent[0][1] == ["token-1"]
        monkeypatch.delenv("XDG_ACTIVATION_TOKEN")
        launcher.AppService().SetActivationToken("token-2")
        assert os.environ["XDG_ACTIVATION_TOKEN"] == 'token-2'
