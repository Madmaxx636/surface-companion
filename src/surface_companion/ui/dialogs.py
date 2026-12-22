from __future__ import annotations

import re
import threading
import time

from PyQt6.QtCore import QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QProgressBar,
                             QScrollArea, QVBoxLayout)

from .. import errorlog
from ..fixes.base import WAITING_PREFIX
from . import icons
from .widgets import LogView, button, label


class JobDialog(QDialog):
    """Runs a daemon job and shows its output live."""
    def __init__(self, parent, backend, title, action, args, on_done=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(640, 420)
        self.backend, self.on_done = backend, on_done
        lay = QVBoxLayout(self)
        self.heading = label(title, "h2")
        self.status = label("Waiting for permission...", "muted")
        self.now = label("", "muted")
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)                      # moving until a percentage shows up in the output
        self.bar.setTextVisible(False)
        self.bar.setMaximumHeight(8)
        self.started = time.monotonic()
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self._tick)
        self.log = LogView()
        self.close_btn = button("Close", on_click=self.accept)
        self.close_btn.setEnabled(False)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.close_btn)
        for w in (self.heading, self.status, self.bar, self.now, self.log):
            lay.addWidget(w)
        lay.addLayout(row)
        self.finished_ok = None
        backend.call(action, args, ok=self._started, err=self._failed)

    def _started(self, res):
        job = res.get("job") if isinstance(res, dict) else None
        if not job:
            self._finish(True, "Done")
            return
        self.status.setText("Working... this can take a few minutes.")
        self.started = time.monotonic()
        self.clock.start()
        self.backend.track(job, self._line, self._finish)

    def _tick(self):
        secs = int(time.monotonic() - self.started)
        self.status.setText(f"Working... {secs // 60}:{secs % 60:02d} so far. You can keep this window open or come back to it.")

    def _line(self, line: str):
        self.log.add(line)
        text = line.strip()
        if not text:
            return
        pct = re.search(r"(\d{1,3})\s*%", text)
        if pct and int(pct.group(1)) <= 100:
            self.bar.setRange(0, 100)
            self.bar.setValue(int(pct.group(1)))
        self.now.setText("Now: " + (text if len(text) < 110 else text[:107] + "…"))

    def _failed(self, msg):
        self.log.add(msg)
        self._finish(False, msg)

    def _finish(self, ok, msg):
        self.finished_ok = ok
        waiting = not ok and msg.startswith(WAITING_PREFIX)
        if not ok and not waiting:
            errorlog.record(f"job: {self.windowTitle()}", msg, level="warning")
        self.clock.stop()
        self.bar.setRange(0, 100)
        self.bar.setValue(100 if ok else 0)
        self.now.setText("")
        self.status.setText(msg if waiting else ("Done. " if ok else "Failed: ") + msg)
        self.close_btn.setEnabled(True)
        self.close_btn.setObjectName("primary")
        self.close_btn.style().unpolish(self.close_btn)
        self.close_btn.style().polish(self.close_btn)
        if self.on_done:
            self.on_done(ok, msg)

    def reject(self):          # don't let Esc close a running job
        if self.close_btn.isEnabled():
            super().reject()


class ChangelogDialog(QDialog):
    """Shows a history text. The text is fetched on a background thread so the window never freezes."""
    loaded = pyqtSignal(str)

    def __init__(self, parent, title: str, loader, note: str = ""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(640, 520)
        lay = QVBoxLayout(self)
        lay.addWidget(label(title, "h2"))
        if note:
            lay.addWidget(label(note, "muted"))
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setPlainText("Loading…")
        lay.addWidget(self.view, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Close", on_click=self.accept))
        lay.addLayout(row)
        self.loaded.connect(self._show)

        def work():
            try:
                text = loader()
            except Exception as e:  # noqa: BLE001 - shown to the person instead of a silent blank window
                text = f"Couldn't load this: {e}"
            self.loaded.emit(text)
        threading.Thread(target=work, daemon=True).start()

    def _show(self, text: str):
        self.view.setPlainText(text)


def confirm(parent, title: str, text: str, detail: str = "", ok_text: str = "Continue", danger=False) -> bool:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning if danger else QMessageBox.Icon.Question)
    box.setWindowTitle(title)
    box.setText(text)
    if detail:
        box.setInformativeText(detail)
    ok = box.addButton(ok_text, QMessageBox.ButtonRole.AcceptRole)
    box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(box.buttons()[-1])
    box.exec()
    return box.clickedButton() is ok


def ask_step(parent, title: str, detail: str) -> str:
    """Ask before one setup step: "apply", "all" (this and the rest), "skip" or "stop"."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle("Set up")
    box.setText(title)
    box.setInformativeText(detail)
    answers = {}
    for key, text, role in (("apply", "Apply", QMessageBox.ButtonRole.AcceptRole),
                            ("all", "Apply all", QMessageBox.ButtonRole.AcceptRole),
                            ("skip", "Skip", QMessageBox.ButtonRole.ActionRole),
                            ("stop", "Stop", QMessageBox.ButtonRole.RejectRole)):
        answers[box.addButton(text, role)] = key
    box.exec()
    return answers.get(box.clickedButton(), "stop")


def notify(parent, title: str, text: str) -> None:
    QMessageBox.information(parent, title, text)


class RiskDialog(QDialog):
    """Big, unmissable warning. The action button stays disabled until the box is ticked; Cancel is the default."""
    def __init__(self, parent, headline, intro, risks, details="", action_text="Install anyway"):
        super().__init__(parent)
        self.setWindowTitle("Warning")
        self.setModal(True)
        self.setMinimumWidth(620)
        lay = QVBoxLayout(self)
        lay.setSpacing(12)
        head = QFrame()
        head.setObjectName("riskhead")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(18, 14, 18, 14)
        ic = QLabel()
        ic.setPixmap(icons.warning_pixmap(44, "#ffffff"))
        hl.addWidget(ic)
        t = QLabel(headline)
        t.setWordWrap(True)
        t.setStyleSheet("font-size: 16pt; font-weight: 700;")
        hl.addWidget(t, 1)
        lay.addWidget(head)
        if intro:
            lay.addWidget(label(intro))
        box = QFrame()
        box.setObjectName("riskbox")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(16, 12, 16, 12)
        bl.setSpacing(8)
        bl.addWidget(label("What can go wrong", "h2"))
        for r in risks:
            lb = QLabel("•  " + r)
            lb.setWordWrap(True)
            bl.addWidget(lb)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(box)
        scroll.setMinimumHeight(min(320, 60 + 44 * len(risks)))
        lay.addWidget(scroll, 1)
        if details:
            self.details = QPlainTextEdit(details)
            self.details.setReadOnly(True)
            self.details.setMaximumHeight(150)
            self.details.hide()
            self.toggle = button("Show what will run", on_click=self._toggle)
            lay.addWidget(self.toggle, 0, Qt.AlignmentFlag.AlignLeft)
            lay.addWidget(self.details)
        self.check = QCheckBox("I understand the risks and want to continue anyway.")
        lay.addWidget(self.check)
        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel = button("Cancel", on_click=self.reject)
        self.go = button(action_text, "dangerfill", self.accept)
        self.go.setEnabled(False)
        self.check.toggled.connect(self.go.setEnabled)
        row.addWidget(self.cancel)
        row.addWidget(self.go)
        lay.addLayout(row)
        self.cancel.setDefault(True)
        self.cancel.setFocus()

    def _toggle(self):
        show = not self.details.isVisible()
        self.details.setVisible(show)
        self.toggle.setText("Hide" if show else "Show what will run")


def confirm_risk(parent, headline, intro, risks, details="", action_text="Install anyway") -> bool:
    return RiskDialog(parent, headline, intro, risks, details, action_text).exec() == QDialog.DialogCode.Accepted
