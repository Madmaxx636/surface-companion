"""The click test window: what the service says the pad sent, against the clicks that reach the window."""
import time

from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from surface_companion.ui import clicktest
from test_ui import _app


class Service:
    """Answers like the daemon: presses are added to `sent` as if the pad had sent them."""
    def __init__(self, fail: str = ""):
        self.sent, self.calls, self.fail, self.running = [], [], fail, True

    def press(self, fingers=1, palm=False):
        self.sent.append({"n": len(self.sent) + 1, "t": time.monotonic(), "fingers": fingers, "palm": palm,
                          "where": "bottom centre", "held": None})

    def call(self, action, args=None, ok=None, err=None):
        self.calls.append((action, args))
        if self.fail:
            err and err(self.fail)
        elif action == "clicktest_start":
            ok({"pads": [{"name": "Microsoft Surface Touchpad", "pressure": False}]})
        elif action == "clicktest_read":
            ok({"presses": [p for p in self.sent if p["n"] > args["since"]], "running": self.running})
        else:
            ok({})


def opened(service):
    app = _app()
    dlg = clicktest.ClickTestDialog(None, service)
    dlg.show()
    QApplication.sendEvent(dlg, QEvent(QEvent.Type.Enter))          # the pointer is over the window
    return app, dlg, dlg.test


def click(test, button=Qt.MouseButton.LeftButton):
    QTest.mouseClick(test, button, pos=QPoint(30, 30))


def test_presses_that_arrive_move_both_numbers():
    service = Service()
    app, dlg, test = opened(service)                                # noqa: F841  (kept: Qt needs it alive)
    for _ in range(3):
        service.press()
        click(test)
        QTest.qWait(30)
    test.poll()
    assert (test.sent.text(), test.arrived.text()) == ("3", "3")
    assert "All 3 presses" in test.verdict.text()
    assert "press 3: 1 finger, bottom centre \u2192 click" in test.log.text()
    dlg.done(0)
    stop = [a for a in service.calls if a[0] == "clicktest_stop"]
    assert stop[0][1]["result"]["sent"] == 3 and stop[0][1]["result"]["arrived"] == 3
    assert "3 presses sent" in dlg.note


def test_a_press_with_no_click_is_reported_as_lost_and_a_right_click_as_such():
    service = Service()
    app, dlg, test = opened(service)                                # noqa: F841
    service.press(fingers=2)
    click(test, Qt.MouseButton.RightButton)
    QTest.qWait(30)
    test.poll()
    assert "right or middle click" in test.verdict.text() and "2 fingers" in test.log.text()
    service.press(palm=True)                                        # nothing arrives for this one
    test.poll()
    assert (test.sent.text(), test.arrived.text()) == ("2", "1")
    test.tally.settle(time.monotonic() + 5)
    test.render()
    assert "1 of 2 presses" in test.verdict.text() and "no click arrived" in test.log.text()
    dlg.done(0)


def test_a_click_on_any_part_of_the_window_counts_once():
    service = Service()
    app, dlg, test = opened(service)                                # noqa: F841
    for widget in (test.verdict, test, dlg):
        QTest.qWait(30)
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton)
    assert test.clicked == 3
    dlg.done(0)
    before = test.clicked
    QTest.mouseClick(dlg, Qt.MouseButton.LeftButton)                # closed: no longer listening
    assert test.clicked == before


def test_presses_made_outside_the_window_are_not_called_lost():
    service = Service()
    app, dlg, test = opened(service)                                # noqa: F841
    QApplication.sendEvent(dlg, QEvent(QEvent.Type.Leave))
    QTest.qWait(20)
    service.press()                                                 # on the desktop, or the title bar
    test.poll()
    assert test.tally.counts()["sent"] == 0
    QApplication.sendEvent(dlg, QEvent(QEvent.Type.Enter))
    QTest.qWait(20)
    service.press()
    test.poll()
    assert test.tally.counts()["sent"] == 1
    dlg.done(0)


def test_without_the_service_only_the_arriving_clicks_are_counted():
    service = Service(fail="The background service is not running")
    app, dlg, test = opened(service)                                # noqa: F841
    click(test)
    assert (test.sent.text(), test.arrived.text()) == ("\u2013", "1")
    assert "Only the clicks that arrive are counted" in test.verdict.text() and test.log.text() == ""
    dlg.done(0)
    assert not [a for a in service.calls if a[0] == "clicktest_stop"]
    assert dlg.note == "only clicks counted: 1"


def test_start_over_forgets_the_earlier_run_and_the_guided_check_uses_it():
    from surface_companion.ui import guided
    service = Service()
    app = _app()                                                    # noqa: F841
    step = guided.default_helpers(service)["touchpad"]()
    assert isinstance(step, clicktest.ClickTest)
    step.show()
    step.start()
    QApplication.sendEvent(step, QEvent(QEvent.Type.Enter))
    service.press()
    click(step)
    step.poll()
    assert step.sent.text() == "1"
    service.sent.clear()
    step.reset()
    assert step.sent.text() == "0" and step.arrived.text() == "0"
    step.stop()
    step.stop()                                                     # closing twice does nothing
    assert [a[0] for a in service.calls].count("clicktest_stop") == 1
