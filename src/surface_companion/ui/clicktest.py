"""The touchpad click test: what the pad sent, next to the clicks that reached this window."""
from __future__ import annotations

import time

from PyQt6 import sip
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QInputDevice
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..hw import touchpad
from . import theme
from .backend import NOT_RUNNING
from .guided import Helper
from .handson import HandsOnDialog
from .widgets import button, label

ARRIVED = {"left": "click", "right": "right click", "middle": "middle click", "": "no click arrived"}
BUTTONS = {Qt.MouseButton.LeftButton: "left", Qt.MouseButton.RightButton: "right", Qt.MouseButton.MiddleButton: "middle"}


class ClickTest(Helper):
    """Counts presses twice: as the touchpad sends them (read by the service) and as clicks arriving in this window."""
    interval = 200

    def __init__(self, backend, lines: int = 3):
        super().__init__()
        self.backend = backend
        self.lines = lines
        self.changed = lambda: None
        self.running = False
        self.generation = 0                       # "Start over" must not take in answers to the earlier run
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        numbers = QHBoxLayout()
        self.sent = self._number(numbers, "sent by the touchpad")
        self.arrived = self._number(numbers, "arrived as clicks")
        self.lay.addLayout(numbers)
        self.verdict = self._quiet(label(""))
        self.verdict.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lay.addWidget(self.verdict)
        self.log = self._quiet(label("", "muted"))
        self.log.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lay.addWidget(self.log)
        self.reset_btn = button("Start over", "link", self.reset)
        self.lay.addWidget(self.reset_btn, 0, Qt.AlignmentFlag.AlignRight)
        self.text.hide()                            # the step or window around this already says what to do
        # wrapped text does not count towards a layout's height, so say what the numbers and lines need
        self.setMinimumHeight(190 + 20 * lines)
        self._clear()

    @staticmethod
    def _quiet(lb: QLabel) -> QLabel:
        """Text that takes no clicks: a right click on selectable text would open a menu in the middle of the test."""
        lb.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        lb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        return lb

    def _number(self, row: QHBoxLayout, caption: str) -> QLabel:
        col = QVBoxLayout()
        col.setSpacing(0)
        n = self._quiet(label("", "big"))
        n.setAlignment(Qt.AlignmentFlag.AlignCenter)
        c = self._quiet(label(caption, "muted"))
        c.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(n)
        col.addWidget(c)
        row.addLayout(col, 1)
        return n

    def _clear(self) -> None:
        self.generation += 1
        self.tally = touchpad.Tally()
        self.since = 0
        self.reading = False                      # the service is reading the pad
        self.asking = False                       # a read is on its way
        self.problem = ""
        self.clicked = 0                          # every click that arrived, matched or not
        self.away: list[list] = []                # [from, to] the pointer was outside the window
        self._last = ("", 0.0)
        self.render()

    # -- running
    def start(self):
        if self.running:
            return
        self.running = True
        app = QApplication.instance()
        app.installEventFilter(self)
        app.aboutToQuit.connect(self.stop)        # an application-wide filter must be gone before Qt is torn down
        self.reset()
        super().start()

    def reset(self):
        self._clear()
        if not self.running:
            return
        if not self.window().underMouse():       # until the pointer arrives, presses belong to something else
            self.away = [[time.monotonic(), None]]
        g = self.generation
        self.backend.call("clicktest_start", ok=lambda r: self._started(g, r), err=lambda m: self._failed(g, m))

    def stop(self):
        if not self.running:
            return
        self.running = False
        super().stop()
        app = QApplication.instance()
        if app:
            app.removeEventFilter(self)
            try:
                app.aboutToQuit.disconnect(self.stop)
            except TypeError:
                pass
        self.tally.settle(time.monotonic())
        if self.reading:
            self.reading = False
            self.backend.call("clicktest_stop", {"result": self.tally.counts()}, ok=lambda _: None, err=lambda _: None)

    def _current(self, generation: int) -> bool:
        return not sip.isdeleted(self) and generation == self.generation

    def _started(self, generation, _result):
        if self._current(generation):
            self.reading = True
            self.render()

    def _failed(self, generation, message):
        if self._current(generation):
            self.reading, self.asking = False, False
            self.problem = str(message)
            if self.problem.startswith("Unknown action"):
                self.problem = "the background service is older than this window. Restart it from the About page."
            elif self.problem.startswith(NOT_RUNNING):
                self.problem = "the background service is not running. Start it from the Home page."
            self.render()

    def poll(self):
        if self.reading and not self.asking:
            self.asking = True
            g = self.generation
            self.backend.call("clicktest_read", {"since": self.since}, ok=lambda r: self._got(g, r),
                              err=lambda m: self._failed(g, m))
        if self.tally.settle(time.monotonic()):
            self.render()

    def _got(self, generation, result):
        if not self._current(generation):
            return
        self.asking = False
        for press in result.get("presses", []):
            self.since = press["n"]
            if not self._outside(press["t"]):     # a press on the desktop or title bar is not a lost click
                self.tally.press(press)
        if self.reading and not result.get("running"):
            self.reading = False
            self.problem = "The touchpad is no longer being read. Press Start over."
        self.tally.settle(time.monotonic())
        self.render()

    # -- what reaches the window
    def eventFilter(self, obj, event):
        if not sip.isdeleted(self) and isinstance(obj, QWidget) and obj.window() is self.window():
            kind = event.type()
            if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                self._click(event)
            elif obj is self.window() and kind == QEvent.Type.Leave:
                if not self.away or self.away[-1][1] is not None:
                    self.away.append([time.monotonic(), None])
            elif obj is self.window() and kind == QEvent.Type.Enter:
                self._back()
        return False

    def _click(self, event):
        side = BUTTONS.get(event.button())
        if not side or event.pointingDevice().type() == QInputDevice.DeviceType.TouchScreen:   # not a tap on the screen
            return
        now = time.monotonic()
        if side == self._last[0] and now - self._last[1] < 0.02:
            return                                # the same press, passed from a child widget up to its parents
        self._last = (side, now)
        self._back()
        self.clicked += 1
        self.tally.click(now, side)
        self.tally.settle(now)
        self.render()

    def _back(self):
        if self.away and self.away[-1][1] is None:
            self.away[-1][1] = time.monotonic()

    def _outside(self, t: float) -> bool:
        return any(a <= t and (b is None or t <= b) for a, b in self.away)

    # -- showing it
    def render(self):
        c = self.tally.counts()
        counting_both = self.reading or bool(c["sent"])
        self.sent.setText(str(c["sent"]) if counting_both else "\u2013")
        self.arrived.setText(str(c["arrived"] + c["taps"] + len(self.tally.clicks)) if counting_both
                             else str(self.clicked))
        if self.problem and not c["sent"]:
            tone, text = "warn", f"Only the clicks that arrive are counted: {self.problem}"
        else:
            tone, text = touchpad.verdict(c)
            if self.problem:
                text += " " + self.problem
        self.verdict.setText(text)
        self.verdict.setStyleSheet(f"color: {theme.colors()[tone]};")
        presses, lines = 0, []
        for press, side in self.tally.done:
            if press is None:
                lines.append(f"a click with no press from the touchpad \u2192 {ARRIVED[side]}")
            else:
                presses += 1
                lines.append(f"press {presses}: {touchpad.describe(press)} \u2192 {ARRIVED[side]}")
        self.log.setText("\n".join(lines[-self.lines:]) if counting_both else "")
        self.changed()

    def summary(self) -> str:
        """One line for the hands-on results in the report."""
        c = self.tally.counts()
        if not c["sent"]:
            return f"only clicks counted: {self.clicked}"
        return (f"{c['sent']} presses sent by the touchpad, {c['arrived']} arrived, {c['lost']} lost, "
                f"{c['right'] + c['middle']} as right or middle click, {c['palm']} marked as palm")


class ClickTestDialog(HandsOnDialog):
    def __init__(self, parent, backend):
        super().__init__(parent, "Touchpad click test",
                         "Keep the pointer over this window and press the touchpad as you normally would, all over it. "
                         "Every press should move both numbers. If a press moves neither, the touchpad missed it.")
        self.setMinimumSize(720, 580)
        self.test = ClickTest(backend, lines=6)
        self.body.addWidget(self.test, 1)
        self.test.changed = self._note
        self.test.start()

    def _note(self):
        self.note = self.test.summary()

    def done(self, r):
        if not sip.isdeleted(self.test):
            self.note = self.test.summary()
            self.test.stop()
        super().done(r)
