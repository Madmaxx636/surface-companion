"""The guided check: remembered answers, the dialog's flow, its live aids, and the parity card that uses them."""
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest

from conftest import put
from surface_companion import parity
from surface_companion.device import Device
from surface_companion.ui import guided, prefs

from test_ui import _app, _base_state, _pump, _win

BOOK = Device(model="Surface Book 2", family="book", is_surface=True)


def _memory(monkeypatch):
    saved = {}
    monkeypatch.setattr(prefs, "get", lambda k, d=None: saved.get(k, d))
    monkeypatch.setattr(prefs, "put", lambda k, v: saved.__setitem__(k, v))
    return saved


def test_answers_are_remembered_per_model_and_can_be_forgotten(monkeypatch):
    saved = _memory(monkeypatch)
    guided.save_answer("Surface Book 2", "sleep", False)
    guided.save_answer("Surface Laptop 3", "sleep", True)
    assert guided.load_answers("Surface Book 2") == {"sleep": False}
    guided.save_answer("Surface Book 2", "sleep", None)
    assert guided.load_answers("Surface Book 2") == {} and guided.load_answers("Surface Laptop 3") == {"sleep": True}
    saved[guided.PREF] = "not json"
    assert guided.load_answers("Surface Laptop 3") == {}


def test_the_dialog_walks_the_questions_and_picks_up_where_it_stopped(monkeypatch):
    app = _app()  # noqa: F841  (kept: Qt needs it alive)
    items = parity.questions(BOOK, {})
    assert [i.id for i in items][:2] == ["keyboard", "touchpad"]
    got = []
    dlg = guided.GuidedCheck(None, items, {"keyboard": True}, lambda i, v: got.append((i, v)))
    assert dlg.index == 1 and "touchpad" in dlg.title.text().lower()                    # keyboard was answered already
    dlg.yes_btn.click()
    dlg.no_btn.click()
    assert got == [("touchpad", True), (items[2].id, False)]
    dlg.skip_btn.click()
    assert dlg.index == 4
    dlg.back_btn.click()
    assert dlg.index == 3
    for _ in range(len(items)):
        if dlg.index < len(items):
            dlg.skip_btn.click()
    assert dlg.title.text() == "That's everything" and not dlg.close_btn.isHidden() and dlg.yes_btn.isHidden()
    assert dlg.windows.text().startswith("Working: 2 · Not working: 1 · Not answered: ")


def test_each_step_offers_its_hands_on_test_and_shows_the_verdict(monkeypatch):
    app = _app()  # noqa: F841  (kept: Qt needs it alive)
    items = [i for i in parity.questions(BOOK, {}) if i.id == "keyboard"]

    class Fake:
        outcome = "fail"

        def exec(self):
            return 0
    dlg = guided.GuidedCheck(None, items, {}, lambda i, v: None, tools={"keyboard": ("keyboard test", Fake)})
    assert dlg.tool_btn.text() == "Open the keyboard test" and not dlg.tool_btn.isHidden()
    dlg.tool_btn.click()
    assert "something's wrong" in dlg.tool_text.text()


def test_the_brightness_watch_notices_a_change(root):
    app = _app()  # noqa: F841  (kept: Qt needs it alive)
    put(root, "/sys/class/backlight/intel/max_brightness", "100")
    put(root, "/sys/class/backlight/intel/brightness", "40")
    w = guided.BrightnessWatch()
    assert "40%" in w.text.text()
    w.poll()
    assert "changed" not in w.text.text()
    put(root, "/sys/class/backlight/intel/brightness", "55")
    w.poll()
    assert "40% → 55%" in w.text.text()


def test_parity_card_scores_the_check_and_the_guided_check_runs_it_first(root, monkeypatch):
    app, w, saved = _win(monkeypatch)
    w.state = _base_state()
    page = w.pages["test"]
    page.update_state(w.state)
    page.on_show()
    assert page.parity_text.text() == "Not checked yet."
    opened = []
    monkeypatch.setattr(guided.GuidedCheck, "exec", lambda self: opened.append([i.id for i in self.items]) or 0)
    page.guided_check()                                           # no health check yet: run it, then ask
    for _ in range(200):
        _pump(app, 0.1)
        if opened:
            break
    assert opened and "touchpad" in opened[0] and not page.running
    assert "% of what was tried works" in page.parity_text.text() and page.parity_rows.count() > 5
    w.close()


def test_the_report_gets_the_remembered_answers(root, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QFileDialog
    app, w, saved = _win(monkeypatch)
    w.state = _base_state()
    page = w.pages["test"]
    guided.save_answer("Surface Laptop 3", "touchpad", False)
    sent = {}
    monkeypatch.setattr(page.b, "call", lambda action, args=None, ok=None, err=None: (sent.update(args or {}), ok("R")))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(tmp_path / "r.txt"), "")))
    page.full_btn.click()
    assert sent["answers"] == {"touchpad": False}
    w.close()


def test_the_sleep_step_starts_the_test_and_shows_how_it_went(monkeypatch):
    app = _app()                                                              # noqa: F841
    calls = []
    results = iter([{"state": "none", "message": ""}, {"state": "running", "message": ""},
                    {"state": "passed", "message": "It slept for 28 seconds and woke by itself."}])

    class Backend:
        def call(self, action, args=None, ok=None, err=None):
            calls.append(action)
            ok and ok(next(results) if action == "sleep_test_result" else {"seconds": 30})
    monkeypatch.setattr(guided, "confirm", lambda *a, **k: True)
    step = guided.default_helpers(Backend())["sleep"]()
    step.run()
    assert calls[-1] == "sleep_test_start" and not step.go_btn.isEnabled()
    step.poll()                                                               # still going to sleep
    assert not step.go_btn.isEnabled()
    step.poll()
    assert step.go_btn.isEnabled() and "woke by itself" in step.text.text()


def test_a_sleep_answer_arriving_after_the_step_is_gone_does_nothing():
    app = _app()                                                              # noqa: F841
    from PyQt6 import sip
    waiting = []

    class Backend:
        def call(self, action, args=None, ok=None, err=None):
            waiting.append(ok)
    step = guided.SleepTest(Backend())
    sip.delete(step)
    waiting[0]({"state": "passed", "message": "x"})
