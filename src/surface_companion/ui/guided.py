"""The guided check: the things only a person can judge, one at a time, each with a way to try it.

Answers are remembered per model, so the check can be stopped and picked up later (trying sleep means putting the
computer to sleep). They feed the Windows-parity score and the diagnostic report.
"""
from __future__ import annotations

import json

from PyQt6 import sip
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QDialog, QFrame, QHBoxLayout, QVBoxLayout, QWidget

from .. import sysfs
from . import prefs, theme
from .dialogs import confirm
from .widgets import button, label

PREF = "parity_answers"

# what to do, to be able to answer the item's question
HOWTO = {
    "keyboard": "Type in any text box, or run the keyboard test below. Think about the login screen too: did it type "
                "there the last time you started up?",
    "touchpad": "Keeping the pointer over this window, press the pad about ten times at your normal pace, near the "
                "corners too. Every press should move both numbers below. If one moves neither, the pad missed it.",
    "touch": "Tap, drag and pinch on the screen, and write with the pen if you have one. The pointer test below shows "
             "what is detected.",
    "brightness": "Press the brightness keys (they may need the Fn key). The box below notices when the brightness "
                  "changes.",
    "rotate": "Turn the screen to portrait (on a Book, detach it and turn it). The box below notices when the picture "
              "rotates.",
    "sleep": "Run the test below, or press the power button or close the lid, wait half a minute, then wake it. You "
             "should get your desktop back as you left it.",
    "hibernate": "Only if you set up Hibernate: hibernate from the power menu, then power on. Your open windows should "
                 "come back. Choose Skip if you don't use it.",
    "wifi": "After the computer has slept, check that Wi-Fi connects by itself and Bluetooth devices reconnect.",
    "camera": "Open a video call or camera app, or take a test photo below.",
    "audio": "Play the speaker test below, record your voice in any app, and plug in headphones to hear the sound move "
             "to them.",
    "detach": "Press Detach on the Surface Book page (or the detach key). The latch should release within a few seconds "
              "without closing your programs.",
    "attach": "Put the screen back on the base, wait about half a minute, and check the keyboard types. The test below "
              "watches for the keyboard and the NVIDIA graphics to come back.",
}


# ------------------------------------------------------------------ remembered answers

def load_answers(model: str) -> dict[str, bool]:
    try:
        data = json.loads(prefs.get(PREF, "") or "{}")
    except (ValueError, TypeError):
        return {}
    mine = data.get(model) if isinstance(data, dict) else None
    return {k: v for k, v in mine.items() if isinstance(v, bool)} if isinstance(mine, dict) else {}


def save_answer(model: str, item_id: str, value: bool | None) -> None:
    """True or False records an answer; None forgets it."""
    try:
        data = json.loads(prefs.get(PREF, "") or "{}")
        if not isinstance(data, dict):
            data = {}
    except (ValueError, TypeError):
        data = {}
    mine = data.get(model)
    mine = mine if isinstance(mine, dict) else {}
    if value is None:
        mine.pop(item_id, None)
    else:
        mine[item_id] = bool(value)
    data[model] = mine
    prefs.put(PREF, json.dumps(data))


# ------------------------------------------------------------------ live aids inside a step

class Helper(QFrame):
    """A live aid inside one step. Its timer only runs while the step is on screen."""
    interval = 500

    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(14, 12, 14, 12)
        self.text = label("", "muted")
        self.lay.addWidget(self.text)
        self.timer = QTimer(self, interval=self.interval)
        self.timer.timeout.connect(self.poll)

    def start(self):
        self.timer.start()

    def stop(self):
        self.timer.stop()

    def poll(self):
        pass

    def good(self, text: str):
        self.text.setText("✓ " + text)
        self.text.setStyleSheet(f"color: {theme.colors()['good']}; font-weight: 600;")


def _brightness() -> int | None:
    """Screen brightness as a percentage, from the first backlight device."""
    for d in sysfs.glob("/sys/class/backlight/*"):
        top = sysfs.read_int(d / "max_brightness")
        now = sysfs.read_int(d / "brightness")
        if top and now is not None:
            return round(100 * now / top)
    return None


class BrightnessWatch(Helper):
    def __init__(self):
        super().__init__()
        self.first = _brightness()
        self.text.setText("No backlight was found, so this can't be noticed automatically." if self.first is None
                          else f"Watching. Brightness is {self.first}%.")

    def poll(self):
        now = _brightness()
        if now is not None and self.first is not None and now != self.first:
            self.good(f"The brightness changed: {self.first}% → {now}%.")


class RotationWatch(Helper):
    def __init__(self):
        super().__init__()
        self.first: bool | None = None
        self.text.setText("Watching for the picture to rotate.")

    def _portrait(self) -> bool | None:
        screen = self.screen()
        if screen is None:
            return None
        size = screen.size()
        return size.height() > size.width()

    def start(self):
        self.first = self._portrait()
        super().start()

    def poll(self):
        now = self._portrait()
        if now is not None and self.first is not None and now != self.first:
            self.good("The picture rotated to " + ("portrait." if now else "landscape."))


class SleepTest(Helper):
    """Suspends the computer with a timed wake-up and reports how it went."""
    interval = 2000

    def __init__(self, backend):
        super().__init__()
        self.backend, self.waiting = backend, False
        self.text.setWordWrap(True)
        self.text.setText("The test puts the computer to sleep. It should wake by itself after about 30 seconds; don't "
                          "touch it until then.")
        self.go_btn = button("Test sleep now", "primary", self.run)
        self.lay.addWidget(self.go_btn, 0, Qt.AlignmentFlag.AlignLeft)
        backend.call("sleep_test_result", ok=self.show_result, err=lambda m: None)

    def run(self):
        if not confirm(self, "Put the computer to sleep now?", "Save your work first. It should wake by itself after "
                       "about 30 seconds.", "If it has not woken after a minute, press the power button once. If nothing "
                       "happens, hold it for 10 seconds, then start it again: the app will know the test failed.",
                       "Sleep now"):
            return
        self.go_btn.setEnabled(False)
        self.text.setStyleSheet("")
        self.text.setText("Going to sleep…")
        self.backend.call("sleep_test_start", ok=self._started, err=self._failed)

    def _started(self, _result):
        if not sip.isdeleted(self):
            self.waiting = True

    def _failed(self, message: str):
        if not sip.isdeleted(self):
            self.go_btn.setEnabled(True)
            self.text.setText(message)

    def poll(self):
        if self.waiting:
            self.backend.call("sleep_test_result", ok=self.show_result, err=lambda m: None)

    def show_result(self, result: dict):
        if sip.isdeleted(self) or result.get("state") in (None, "none", "running"):
            return                                    # the person may have moved to another step meanwhile
        self.waiting = False
        self.go_btn.setEnabled(True)
        self.go_btn.setText("Test again")
        if result["state"] == "passed":
            self.good(result["message"])
        else:
            self.text.setText("Last test: " + result["message"])
            self.text.setStyleSheet(f"color: {theme.colors()['warn']}; font-weight: 600;")


# ------------------------------------------------------------------ the dialog

class GuidedCheck(QDialog):
    """`items` are parity items that have a question. `tools` maps an item id to (name, make_dialog); the dialog is a
    hands-on test whose own verdict is shown as a hint. `helpers` maps an item id to a Helper factory."""
    def __init__(self, parent, items, answers: dict[str, bool], on_answer, tools: dict | None = None,
                 helpers: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("Check with me")
        self.setMinimumSize(640, 540)
        self.setModal(True)
        self.items, self.answers, self.on_answer = list(items), dict(answers), on_answer
        self.tools, self.helpers = tools or {}, helpers or {}
        self.helper: Helper | None = None
        self.index = next((i for i, it in enumerate(self.items) if it.id not in self.answers), 0)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(10)
        self.progress = label("", "muted")
        self.title = label("", "h1")
        self.windows = label("", "muted")
        self.howto = label("")
        for w in (self.progress, self.title, self.windows, self.howto):
            lay.addWidget(w)
        self.area = QWidget()
        self.area_lay = QVBoxLayout(self.area)
        self.area_lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.area)
        tool_row = QHBoxLayout()
        self.tool_btn = button("Try it", on_click=self._try)
        self.tool_text = label("", "muted")
        tool_row.addWidget(self.tool_btn)
        tool_row.addWidget(self.tool_text, 1)
        lay.addLayout(tool_row)
        lay.addStretch(1)
        self.question = label("", "h2")
        lay.addWidget(self.question)
        row = QHBoxLayout()
        self.back_btn = button("Back", "link", lambda: self.show_item(self.index - 1))
        self.skip_btn = button("Skip for now", "link", self._skip)
        self.no_btn = button("No, something's wrong", "danger", lambda: self._answer(False))
        self.yes_btn = button("Yes, it works", "primary", lambda: self._answer(True))
        self.close_btn = button("Close", "primary", self.accept)
        for b in (self.back_btn, self.skip_btn):
            row.addWidget(b)
        row.addStretch(1)
        for b in (self.no_btn, self.yes_btn, self.close_btn):
            row.addWidget(b)
        lay.addLayout(row)
        for b in (self.back_btn, self.skip_btn, self.no_btn, self.yes_btn, self.close_btn, self.tool_btn):
            b.setAutoDefault(False)                         # pressing Enter in a test must not answer the question
        self.show_item(self.index)

    # -- moving through the list
    def show_item(self, i: int):
        self._drop_helper()
        if i >= len(self.items):
            self._finished()
            return
        self.index = max(0, i)
        it = self.items[self.index]
        self.progress.setText(f"{self.index + 1} of {len(self.items)} · {it.area}")
        self.title.setText(it.title)
        self.windows.setText("On Windows: " + it.windows)
        self.howto.setText(HOWTO.get(it.id, ""))
        self.question.setText(it.ask)
        factory = self.helpers.get(it.id)
        if factory:
            self.helper = factory()
            self.area_lay.addWidget(self.helper)
            self.helper.start()
        tool = self.tools.get(it.id)
        self.tool_btn.setVisible(bool(tool))
        self.tool_text.setText("")
        if tool:
            self.tool_btn.setText(f"Open the {tool[0]}")
        said = self.answers.get(it.id)
        if said is not None:
            self.tool_text.setText("You answered " + ("yes" if said else "no") + " before.")
        for w in (self.howto, self.windows, self.question, self.back_btn, self.skip_btn, self.no_btn, self.yes_btn):
            w.setVisible(True)
        self.back_btn.setEnabled(self.index > 0)
        self.close_btn.setVisible(False)
        self._make_room()

    def _make_room(self):
        """Grow to fit the step: wrapped text does not count towards a window's smallest size."""
        need = self.layout().totalHeightForWidth(self.width())
        if need > self.height():
            self.resize(self.width(), need)

    def _finished(self):
        self.index = len(self.items)
        yes = sum(1 for it in self.items if self.answers.get(it.id) is True)
        no = sum(1 for it in self.items if self.answers.get(it.id) is False)
        left = len(self.items) - yes - no
        self.progress.setText("Done")
        self.title.setText("That's everything")
        self.windows.setText(f"Working: {yes} · Not working: {no}" + (f" · Not answered: {left}" if left else ""))
        self.howto.setText("Run it again any time. The answers go into the diagnostic report, so “Full diagnostic "
                           "report” after this sends them along.")
        self.tool_btn.setVisible(False)
        self.tool_text.setText("")
        for w in (self.question, self.back_btn, self.skip_btn, self.no_btn, self.yes_btn):
            w.setVisible(False)
        self.windows.setVisible(True)
        self.close_btn.setVisible(True)

    def _answer(self, value: bool):
        it = self.items[self.index]
        self.answers[it.id] = value
        self.on_answer(it.id, value)
        self.show_item(self.index + 1)

    def _skip(self):
        self.show_item(self.index + 1)

    def _try(self):
        it = self.items[self.index]
        name, make = self.tools[it.id]
        dlg = make()
        dlg.exec()
        verdict = {"ok": "it works", "fail": "something's wrong"}.get(dlg.outcome)
        self.tool_text.setText(f"You marked the {name}: {verdict}." if verdict else "")

    def _drop_helper(self):
        if self.helper is not None:
            self.helper.stop()
            self.area_lay.removeWidget(self.helper)
            self.helper.setParent(None)
            self.helper.deleteLater()
            self.helper = None

    def done(self, r):
        self._drop_helper()
        super().done(r)


def default_tools(parent, backend, family: str) -> dict:
    """The hands-on test that goes with each item."""
    from .handson import CameraTest, DetachTest, KeyboardTest, PointerTest, SpeakerTest
    return {
        "keyboard": ("keyboard test", lambda: KeyboardTest(parent)),
        "touch": ("pointer test", lambda: PointerTest(parent)),
        "camera": ("camera test", lambda: CameraTest(parent, backend.run_local)),
        "audio": ("speaker test", lambda: SpeakerTest(parent)),
        "detach": ("detach test", lambda: DetachTest(parent, family)),
        "attach": ("re-attach test", lambda: DetachTest(parent, family)),
    }


def default_helpers(backend) -> dict:
    from .clicktest import ClickTest                      # it builds on Helper, so it cannot be imported above
    return {"touchpad": lambda: ClickTest(backend), "brightness": BrightnessWatch, "rotate": RotationWatch,
            "sleep": lambda: SleepTest(backend)}
