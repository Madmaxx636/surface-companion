"""First-run setup: check the device, choose, set up, carry on after a restart, then test. And the guided tour."""
from __future__ import annotations

import json

from PyQt6.QtCore import QPoint, QTimer, Qt
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QProgressBar, QScrollArea,
                             QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import errorlog, parity, records, sysfs, systemtest
from ..device import Device
from ..fixes.base import WAITING_PREFIX
from ..fixes.pl4 import APPLY_AGAIN
from ..hw import inputswitch
from . import guided, prefs, theme
from .backend import NOT_RUNNING
from .dialogs import confirm, notify
from .widgets import Card, Collapsible, LogView, Pill, Row, button, label

SCAN_STEPS = [
    ("state", "Identifying your Surface", "get_state"),
    ("software", "Checking your system and installed software", "get_software"),
    ("kernel", "Looking for the linux-surface kernel", "get_kernel"),
    ("slow", "Checking touch, pen and cameras", "get_slow_state"),
    ("fixes", "Looking for fixes that apply to your model", "get_fixes"),
    ("updates", "Checking for updates", "check_updates"),
]


class ScanRow(QWidget):
    def __init__(self, text):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        self.mark = QLabel("○")
        self.mark.setFixedWidth(22)
        self.text = QLabel(text)
        self.note = QLabel("")
        self.note.setObjectName("muted")
        lay.addWidget(self.mark)
        lay.addWidget(self.text, 1)
        lay.addWidget(self.note)

    def running(self):
        self.mark.setText("…")
        self.text.setStyleSheet("font-weight: 600;")

    def done(self, ok=True, note=""):
        c = theme.colors()
        self.mark.setText("✓" if ok else "!")
        self.mark.setStyleSheet(f"color: {c['good'] if ok else c['warn']}; font-weight: 700;")
        self.text.setStyleSheet("")
        self.note.setText(note)


def summarize(data: dict) -> dict:
    """Turn raw scan data into what the results page shows. Pure function, easy to test."""
    st, sw, kn = data.get("state") or {}, data.get("software") or {}, data.get("kernel") or {}
    slow, fixes = data.get("slow") or {}, data.get("fixes") or []
    dev = st.get("device", {})
    system = sw.get("system", {})
    ups = data.get("updates") or {"updates": [], "warnings": []}
    # kernel verdict
    if not kn:
        verdict = "Couldn't look up kernel versions."
    elif kn.get("installed") and not kn.get("running_is_surface"):
        verdict = (f"linux-surface {kn['installed']} is installed, but you're running {kn['running']}. Restart and "
                   "choose the surface kernel in the boot menu.")
    elif kn.get("installed") and kn.get("available") and kn["installed"] != kn["available"]:
        verdict = f"Update available: {kn['installed']} → {kn['available']} (linux-surface kernel)."
    elif kn.get("installed"):
        verdict = "You have the newest kernel from the repository."
    elif kn.get("available"):
        verdict = f"The linux-surface kernel is not installed. Version {kn['available']} is available."
    elif not kn.get("repo") and kn.get("latest_release"):
        verdict = (f"The linux-surface kernel is not installed, and this system can't see the repository yet. The "
                   f"newest release is {kn['latest_release']}.")
    else:
        verdict = "No linux-surface kernel found for this system."
    feats = []
    disp = st.get("display", {})
    perf = st.get("performance", {})
    bat = st.get("battery", {})
    th = st.get("thermal", {})
    feats += [("Screen brightness", bool(disp.get("screen"))), ("Keyboard backlight", bool(disp.get("keyboard"))),
              ("Performance profiles", bool(perf.get("available"))),
              ("Battery charge limit", bat.get("charge_limit") is not None),
              ("Fan speed readout", bool(th.get("fans")) or bool(th.get("fan_levels"))),
              ("Touchscreen", bool(slow.get("pen", {}).get("touch_devices"))),
              ("Surface Pen", bool(slow.get("pen", {}).get("pen_devices"))),
              ("Camera", bool(slow.get("camera", {}).get("video_nodes")))]
    if dev.get("family") == "book" or dev.get("has_dtx"):
        feats.append(("Detachable screen", bool(st.get("book", {}).get("dtx"))))
    rec = [f for f in fixes if f["level"] == "recommended" and f["status"] == "available"]
    opt = [f for f in fixes if f["level"] != "recommended" and f["status"] == "available" and f["level"] != "advisory"]
    return {"dev": dev, "system": system, "kernel": kn, "verdict": verdict, "features": feats,
            "recommended_fixes": rec, "optional_fixes": opt, "updates": ups["updates"], "warnings": ups["warnings"], "book": st.get("book") or {},
            "distro": sw.get("distro", {}), "assessment": sw.get("assessment", {"level": "supported", "reasons": []}),
            "components": sw.get("components", []), "battery": bat, "memory_mb": (st.get("clocks") or {}).get("memory", {}).get("total_mb")}


# What every supported Surface gets; a component a model or distribution can't use is skipped by the planner.
# Both CPU-limit fixes make the machine hotter: they are ticked, and the wizard asks once before including them.
OPT_IN_SETUP = ("pl4-current-limit", "pl4-current-limit-module")
# Optional fixes that a Surface Book (and the other models they apply to) is hard to live with out of: the CPU stuck at
# 1.6 GHz, the graphics chip stopping sleep or detach, a performance-mode driver that won't load. Ticked by default;
# every other optional fix that applies to the model is offered too, unticked. A question can still turn any of them off.
NEEDED_SETUP = OPT_IN_SETUP + ("nvidia-sleep-hooks", "nvidia-persistenced-off", "thermald-config",
                               "platform-profile-driver")
# Everyday comforts the setup offers, unticked unless a question answered yes: sleep and wake, swap, hibernation.
COMFORT_SETUP = ("zram-swap", "hibernate-swap", "gpe-lid-wake", "kbd-wake-sam", "kbd-wake-usb", "sam-nowake", "no-wake",
                 "dualboot-clock")
SOFTWARE_GROUP = "Surface software"
GROUP_ORDER = (SOFTWARE_GROUP, "Sleep", "Power", "Memory", "Performance", "Boot", "Graphics")
BASE_COMPONENTS = ("kernel", "iptsd", "libwacom", "secureboot", "control", "thermald", "dtx")


def setup_items(summary: dict) -> list[dict]:
    """What the wizard offers to do. Unsupported systems are never auto-set-up here: they need the full warning."""
    items = []
    s = summary
    asm = s["assessment"]["level"]
    sysd = s["system"]
    fam = s["distro"].get("family")
    can = asm == "supported" and fam in ("debian", "fedora", "arch") and not s["distro"].get("immutable")
    if can and not sysd.get("repo"):
        items.append({"id": "repo", "title": "Set up the linux-surface repository",
                      "why": "Needed to find and update Surface kernels and drivers.",
                      "action": "setup_repo", "args": {}})
    comps = {c["id"]: c for c in s["components"]}
    if can:
        kernel_there = comps.get("kernel", {}).get("installed") or s["kernel"].get("installed")
        ids = [i for i in BASE_COMPONENTS if comps.get(i, {}).get("installable") and not comps[i].get("installed")
               and not (kernel_there and i in ("kernel", "secureboot"))]
        if ids:
            items.append({"id": "install", "title": "Install the Surface kernel, touch support and tools" if "kernel" in ids
                          else "Install missing Surface packages",
                          "why": ", ".join(comps[i].get("title", i) for i in ids) + ".",
                          "action": "install", "args": {"ids": ids, "accept_unsupported": False},
                          "reboot": any(comps[i].get("reboot") for i in ids)})
    gpu = (s.get("book") or {}).get("dgpu")
    if can and gpu and gpu.get("driver") != "nvidia":
        items.append({"id": "nvidia", "title": "Install the NVIDIA driver",
                      "why": "For the separate graphics chip. You see the exact packages before anything is installed.",
                      "action": "nvidia", "args": {}})
    updates = [u for u in s["updates"] if u["name"] != "surface-companion"]     # the app updates itself, not mid-setup
    if can and updates:
        items.append({"id": "update", "title": f"Update {len(updates)} Surface package" + ("s" if len(updates) != 1 else ""),
                      "why": ", ".join(u["name"] for u in updates[:4]) + ("…" if len(updates) > 4 else ""),
                      "action": "apply_updates", "args": {"pkgs": [u["name"] for u in updates]}})
    for f in s["recommended_fixes"]:
        if f["scope"] == "system" and f["applicable"]:
            items.append({"id": "fix-" + f["id"], "title": f["title"], "why": f["summary"], "group": f.get("category"),
                          "reboot": f.get("reboot", False), "note": f.get("note", ""), "heat": f["id"] in OPT_IN_SETUP,
                          "action": "apply_fix", "args": {"id": f["id"]}})
    for f in s["optional_fixes"]:                    # every optional fix that applies here; only the needed ones start ticked
        if f["scope"] == "system" and f["applicable"]:
            needed = f["id"] in NEEDED_SETUP
            items.append({"id": "fix-" + f["id"], "title": f["title"], "why": f["summary"], "optional": not needed,
                          "needed": needed, "untested": f["summary"].lower().startswith("untested") or "untested on hardware" in f["summary"].lower(),
                          "group": f.get("category"), "reboot": f.get("reboot", False), "note": f.get("note", ""),
                          "heat": f["id"] in OPT_IN_SETUP, "action": "apply_fix", "args": {"id": f["id"]}})
    for it in items:
        it.setdefault("group", SOFTWARE_GROUP)
    return items


# What the questions page asks. "yes" turns those fixes on, "no" turns those off (usually their opposite). A question
# is only shown when one of its fixes is on offer for this model.
QUESTIONS = (
    {"id": "keys", "text": "Should pressing a key wake it from sleep?", "yes": ("kbd-wake-sam", "kbd-wake-usb"),
     "no": ("sam-nowake",),
     "help": "On a Surface Laptop, waking from the keyboard also lets battery and charger updates wake it every few "
             "minutes. Answer No to stop those instead (the lid and power button still wake it)."},
    {"id": "lid", "text": "Should opening the lid wake it?", "yes": ("gpe-lid-wake",), "no": (),
     "help": "Needs the surface_gpe driver, which the Surface kernel includes."},
    {"id": "bag", "text": "Does it wake up by itself when it is in a bag?", "yes": ("no-wake",), "no": (),
     "help": "Yes stops the lid and USB from waking it; the power button still does."},
    {"id": "hibernate", "text": "Do you want Hibernate (save everything to disk and power off)?",
     "yes": ("hibernate-swap",), "no": (),
     "help": "Makes a swap file as big as your memory. It won't work while Secure Boot has the kernel locked down."},
    {"id": "zram", "text": "Use compressed memory (zram) so it stays quick when memory runs low?", "yes": ("zram-swap",),
     "no": (), "help": "Recommended, and most useful with 8 GB of memory or less. Needs no restart."},
    {"id": "windows", "text": "Do you also start Windows on this computer?", "yes": ("dualboot-clock",), "no": (),
     "help": "Stops the clock being wrong after switching between Linux and Windows."},
    {"id": "speed", "text": "Do you want the most speed, even if it runs hotter and the fan gets louder?",
     "yes": ("pl4-current-limit", "pl4-current-limit-module"), "no": (),
     "help": "Raises the CPU's current limit so it holds its clock speed under load. It is what lifts a Surface Book 2 "
             "from 1.6 GHz."},
)
ANSWERS = ("No preference", "Yes", "No")


def questions_for(items: list[dict]) -> list[dict]:
    """The questions that matter on this machine: those with at least one fix in the offer."""
    have = {it["id"] for it in items}
    out = []
    for q in QUESTIONS:
        ids = [f for f in q["yes"] + q["no"] if "fix-" + f in have]
        if ids:
            default = "Yes" if any(("fix-" + f in have) and not _item(items, "fix-" + f).get("optional") for f in q["yes"]) \
                else "No preference"
            out.append({**q, "default": default})
    return out


def _item(items: list[dict], item_id: str) -> dict:
    return next(it for it in items if it["id"] == item_id)


def ticks(items: list[dict], answers: dict[str, str]) -> dict[str, bool]:
    """Which items start ticked. Recommended ones are on, optional ones off, and the answers change that."""
    on = {it["id"]: not it.get("optional") for it in items}
    for q in QUESTIONS:
        a = answers.get(q["id"], "No preference")
        if a == "No preference":
            continue
        for f in q["yes"]:
            if "fix-" + f in on:
                on["fix-" + f] = a == "Yes"
        for f in q["no"]:
            if "fix-" + f in on:
                on["fix-" + f] = a == "No"
    return on


class Pick:
    """One row of the customize list, answering isChecked() like a checkbox."""
    def __init__(self, node: QTreeWidgetItem):
        self.node = node

    def isChecked(self) -> bool:
        return self.node.checkState(0) == Qt.CheckState.Checked

    def setChecked(self, on: bool):
        self.node.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)


# ------------------------------------------------------------------ what setup remembers between runs

RESUME_PREF = "setup_resume"        # steps left to finish or check after a restart
LATER_PREF = "firstrun_later"       # the window was closed without finishing: ask again after the next start-up
MAX_ASKS = 3
STEP_ORDER = {"setup_repo": 0, "install": 1, "apply_updates": 2, "apply_fix": 3, "nvidia": 4}
BLOCKING = ("setup_repo", "install")                     # if these fail, the software steps after them are pointless
BUSY = "Another change is already in progress"
MOK_NOTE = ("A blue screen (“Perform MOK management”) may appear: choose Enroll MOK, then Continue, then Yes, and type "
            "the password surface. It lets Secure Boot accept the Surface kernel.")
STEP_LOOK = {"queued": ("Waiting", "muted"), "running": ("Working…", "link"), "done": ("Done", "good"),
             "failed": ("Failed", "bad"), "skipped": ("Skipped", "muted"), "needs_you": ("Needs a restart", "warn"),
             "terminal": ("In a terminal", "warn")}


def boot_id() -> str:
    return records.boot_id()


def load_resume() -> dict | None:
    try:
        data = json.loads(prefs.get(RESUME_PREF, "") or "null")
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        return None
    tries = data.get("tries")
    steps = [{**s, "args": s.get("args") or {}, "msg": str(s.get("msg") or "")} for s in data["steps"]
             if isinstance(s, dict) and all(isinstance(s.get(k), str) for k in ("id", "title", "action", "status"))
             and isinstance(s.get("args") or {}, dict)]
    return {"boot": str(data.get("boot", "")), "tries": tries if isinstance(tries, int) and tries >= 0 else 0,
            "steps": steps}


def save_resume(data: dict | None) -> None:
    prefs.put(RESUME_PREF, json.dumps(data) if data else "")


def _later() -> dict:
    try:
        data = json.loads(prefs.get(LATER_PREF, "") or "{}")
    except (ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    n = data.get("n")
    return {"boot": data.get("boot"), "n": n if isinstance(n, int) else 0}


def snoozed() -> bool:
    """Closed without finishing during this start-up, or often enough that asking again would be nagging."""
    d = _later()
    return d.get("boot") == boot_id() or d.get("n", 0) >= MAX_ASKS


def restart_needed(results: list[tuple[dict, str, str]]) -> bool:
    for it, status, _msg in results:
        if status == "needs_you":
            return True
        if status == "done" and (it.get("reboot") or it["action"] == "apply_updates"):
            return True
        if it["action"] == "nvidia" and status in ("done", "terminal"):
            return True
    return False


def _keep(it: dict) -> dict:
    """The part of a setup item worth remembering across a restart."""
    return {k: it[k] for k in ("id", "title", "action", "args", "reboot") if k in it}


class WelcomeWizard(QDialog):
    """First start: check the computer, choose, set up, then restart or prove that it works."""
    WELCOME, SCAN, PLAN, INSTALL, FINISH = range(5)

    def __init__(self, win, resume: dict | None = None):
        super().__init__(win)
        self.win, self.b = win, win.backend
        self.data: dict = {}
        self.summary: dict = {}
        self.items: list[dict] = []
        self.checks: list[tuple[Pick, dict]] = []
        self.nodes: dict[str, QTreeWidgetItem] = {}
        self.answers: dict[str, str] = {}
        self.want_tour = False
        self.running = False
        self.closed = False
        self.restarting = False
        self.resume = resume
        self._notes: list[str] = []
        self.questions: list[dict] = []
        self.results: list[tuple[dict, str, str]] = []
        self.checked: dict[str, dict] = {}
        self.setWindowTitle("Set up your Surface")
        self.setMinimumSize(640, 480)                         # a Surface Go at 200% is about 960 × 600
        room = self.screen().availableGeometry()
        self.resize(min(780, room.width() - 32), min(660, room.height() - 64))
        self.setModal(True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 20)
        self.dots = QLabel("")
        self.dots.setObjectName("muted")
        outer.addWidget(self.dots)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self.nav = QHBoxLayout()
        self.skip_btn = button("Skip setup", "link", self._skip)
        self.later_btn = button("I'll restart later", on_click=self._finish)
        self.next_btn = button("Next", "primary", self._next)
        self.nav.addWidget(self.skip_btn)
        self.nav.addStretch(1)
        self.nav.addWidget(self.later_btn)
        self.nav.addWidget(self.next_btn)
        for quiet in (self.skip_btn, self.later_btn):         # Enter means "carry on", never "skip"
            quiet.setAutoDefault(False)
        outer.addLayout(self.nav)
        self._build_welcome()
        self._build_scan()
        self._build_plan()
        self._build_install()
        self._build_finish()
        if resume:
            self._continue_setup()
        else:
            self._go(self.WELCOME)

    # ---------------------------------------------------------------- pages
    def _page(self, title, sub=""):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 8)
        lay.setSpacing(12)
        lay.addWidget(label(title, "h1"))
        if sub:
            lay.addWidget(label(sub, "muted"))
        self.stack.addWidget(w)
        return lay

    def _scroll(self, lay):
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        body = QVBoxLayout(inner)
        body.setContentsMargins(0, 0, 8, 0)
        body.setSpacing(12)
        sc.setWidget(inner)
        lay.addWidget(sc, 1)
        return body

    def _build_welcome(self):
        lay = self._page("Set up your Surface", "Surface Companion checks your computer, sets up what your model needs, "
                                                "and then tests that it works.")
        c = Card("What happens")
        for t in ("It checks your model, system and what is already installed",
                  "You see what it wants to set up and answer a few questions",
                  "It sets everything up, asking for your password when it has to",
                  "If a restart is needed, it carries on by itself afterwards",
                  "It tests your Surface and shows what works"):
            c.add(label("•  " + t))
        c.add(label("Nothing is changed until you press “Set up”.", "muted"))
        lay.addWidget(c)
        lay.addStretch(1)

    def _build_scan(self):
        lay = self._page("Checking your Surface", "This takes a few seconds. Checking for updates needs the network.")
        c = Card()
        self.scan_rows: dict[str, ScanRow] = {}
        for key, text, _ in SCAN_STEPS:
            r = ScanRow(text)
            self.scan_rows[key] = r
            c.add(r)
        self.bar = QProgressBar()
        self.bar.setRange(0, len(SCAN_STEPS))
        self.bar.setTextVisible(False)
        c.add(self.bar)
        lay.addWidget(c)
        lay.addStretch(1)

    def _build_plan(self):
        lay = self._page("Choose what to set up", "What your model needs is already ticked. Click a line to read what "
                                                  "it does.")
        body = self._scroll(lay)
        self.plan_head = QVBoxLayout()
        body.addLayout(self.plan_head)
        row = QHBoxLayout()
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(18)
        self.tree.setMinimumSize(300, 300)
        self.tree.itemChanged.connect(self._on_tree_changed)
        self.tree.currentItemChanged.connect(lambda cur, _prev: self._show_detail(cur))
        row.addWidget(self.tree, 3)
        side = Card()
        self.detail_title = label("", "h2")
        self.detail_text = label("", "muted")
        self.detail_flags = label("")
        side.add(self.detail_title)
        side.add(self.detail_text)
        side.add(self.detail_flags)
        side.lay.addStretch(1)
        row.addWidget(side, 2)
        body.addLayout(row, 1)
        self.setup_note = label("", "muted")
        body.addWidget(self.setup_note)
        body.addWidget(button("Preview without changing anything", "link", self._preview), 0, Qt.AlignmentFlag.AlignLeft)
        self.questions_body = QVBoxLayout()                  # below the list: the answers move the ticks above
        body.addLayout(self.questions_body)
        self.answer_boxes: dict[str, QComboBox] = {}

    def _build_install(self):
        lay = self._page("Setting up", "This can take a few minutes. Keep the computer plugged in if you can.")
        self.steps_body = self._scroll(lay)
        self.now_text = label("", "muted")
        lay.addWidget(self.now_text)
        details = Collapsible("Details", "everything the installer prints")
        self.log = LogView()
        details.body_lay.addWidget(self.log)
        lay.addWidget(details)

    def _build_finish(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 8)
        self.finish_title = label("", "h1")
        lay.addWidget(self.finish_title)
        self.finish_body = self._scroll(lay)
        self.stack.addWidget(w)

    # ---------------------------------------------------------------- flow
    def _go(self, i: int):
        i = max(0, min(self.stack.count() - 1, i))
        self.stack.setCurrentIndex(i)
        names = ["Welcome", "Check", "Choose", "Set up", "Finish"]
        self.dots.setTextFormat(Qt.TextFormat.RichText)
        self.dots.setText("   ›   ".join(f"<b>{n}</b>" if k == i else n for k, n in enumerate(names)))
        self.skip_btn.setVisible(i in (self.WELCOME, self.SCAN, self.PLAN))
        self.later_btn.setVisible(False)
        self.next_btn.setVisible(True)
        self.next_btn.setEnabled(i not in (self.SCAN, self.INSTALL))
        self.next_btn.setText({0: "Check my Surface", 1: "Checking…", 2: "Continue", 3: "Setting up…", 4: "Finish"}[i])
        self.next_btn.setAutoDefault(True)
        self.next_btn.setDefault(True)
        self.next_btn.setFocus()
        if i == self.SCAN:
            self._start_scan()
        if i == self.PLAN:
            self._refresh_setup_button()

    def _next(self):
        i = self.stack.currentIndex()
        if i == self.WELCOME:
            self._go(self.SCAN)
        elif i == self.PLAN:
            self._run_selected()
        elif i == self.FINISH:
            if self.restarting:
                self._restart()
            else:
                self._finish()

    def _skip(self):
        if confirm(self, "Skip setup?", "You can run setup again any time from “Setup and tour…” at the bottom left.",
                   "", "Skip"):
            self._finish()

    def _finish(self):
        prefs.put("firstrun_done", True)
        prefs.put(LATER_PREF, "")
        self.accept()

    def _finish_with_tour(self):
        self.want_tour = True
        self._finish()

    def reject(self):
        if self.running and not confirm(self, "Setup is still working",
                                        "The current step carries on in the background, but the steps after it "
                                        "won't run.", "", "Close anyway", danger=True):
            return
        if not prefs.get("firstrun_done", False) and not self.resume and not self.restarting:
            prefs.put(LATER_PREF, json.dumps({"boot": boot_id(), "n": _later().get("n", 0) + 1}))
        self.running = False
        self.closed = True
        self._queue = []
        super().reject()

    # ---------------------------------------------------------------- scan
    def _start_scan(self):
        self.data = {}
        self.bar.setValue(0)
        for r in self.scan_rows.values():
            r.mark.setText("○")
            r.note.setText("")
        self._scan_step(0)

    def _scan_step(self, i: int):
        if i >= len(SCAN_STEPS):
            self._scan_done()
            return
        key, _, action = SCAN_STEPS[i]
        row = self.scan_rows[key]
        row.running()

        def finish(ok, payload=None, note=""):
            if self.closed:
                return
            if payload is not None:                       # a failed update check still says why
                self.data[key] = payload
            row.done(ok, note)
            self.bar.setValue(i + 1)
            QTimer.singleShot(120, lambda: self._scan_step(i + 1))   # a beat so each step is visible

        if key == "updates":
            kn = self.data.get("kernel") or {}
            if not kn.get("repo"):
                finish(False, {"updates": [], "warnings": []}, "repository not set up")
                return

            def job_done(ok, msg):
                if ok:
                    try:
                        res = json.loads(msg)
                        n = len(res["updates"])
                    except (ValueError, KeyError, TypeError):
                        ok, msg = False, "The update check gave an answer that couldn't be read."
                    else:
                        finish(True, res, f"{n} available" if n else "up to date")
                        return
                finish(False, {"updates": [], "warnings": [msg]}, "couldn't check")
            self.b.call(action, ok=lambda r: self.b.track(r["job"], lambda l: None, job_done) if isinstance(r, dict) and "job" in r
                        else finish(False, None, "needs the background service"),
                        err=lambda m: finish(False, None, "needs the background service"))
            return
        self.b.call(action, ok=lambda r: finish(True, r, self._note(key, r)), err=lambda m: finish(False, None, "unavailable"))

    @staticmethod
    def _note(key, r):
        try:
            if key == "state":
                return r["device"]["model"]
            if key == "kernel":
                return r.get("available") or r.get("latest_release") or ""
            if key == "fixes":
                n = len([f for f in r if f["level"] == "recommended" and f["status"] == "available"])
                return f"{n} recommended" if n else "none needed"
        except (KeyError, TypeError, AttributeError):
            pass                                          # the note is decoration; the scan must go on
        return ""

    def _scan_done(self):
        if self.closed:
            return
        try:
            self._fill_plan()
        except Exception as e:  # noqa: BLE001 - never leave first start on "Checking…"
            errorlog.record("window: first start", exc=e)
            self.data = {}                                # offer nothing, but still let it go on and test
            self._fill_plan()
            self.plan_head.addWidget(label("Part of the check could not be read, so nothing is offered to set up. It "
                                           "was saved to the bug log.", "muted"))
        QTimer.singleShot(350, lambda: self.closed or self._go(self.PLAN))

    def _fill_plan(self):
        self.summary = summarize(self.data)
        self.items = setup_items(self.summary)
        self._fill_plan_head()
        self._fill_questions()
        self._read_answers()
        self._fill_setup()

    # ---------------------------------------------------------------- plan
    def _clear(self, lay):
        while lay.count():
            w = lay.takeAt(0).widget()
            if w:
                w.setParent(None)
                w.deleteLater()

    def _fill_plan_head(self):
        s = self.summary
        self._clear(self.plan_head)
        d, sysd = s["dev"], s["system"]
        c = Card()
        c.add(label(d.get("model") or "Unknown device", "h2"))
        sb = sysd.get("secure_boot", "unknown")
        bits = [s["distro"].get("name", ""), f"kernel {d.get('kernel', '')}", f"Secure Boot {sb}"]
        if s.get("memory_mb"):
            bits.append(f"{s['memory_mb'] / 1024:.0f} GB memory")
        c.add(label(" · ".join(b for b in bits if b), "muted"))
        c.add(label(s["verdict"]))
        if not d.get("is_surface"):
            c.add(label("This doesn't look like a Surface device, so some features will be missing.", "muted"))
        if s["assessment"]["level"] != "supported":
            c.add(label("<b>Note:</b> " + " ".join(s["assessment"]["reasons"][:1]), "muted"))
        for warning in s["warnings"][:2]:                       # e.g. the repository could not be reached
            c.add(label(warning, "muted"))
        self.plan_head.addWidget(c)

    def _fill_questions(self):
        self._clear(self.questions_body)
        self.answer_boxes = {}
        self.questions = questions_for(self.items)
        if not self.questions:
            return
        c = Card("A few questions", "Your answers change what is ticked in the list above.")
        self.questions_body.addWidget(c)
        for q in self.questions:
            top = QHBoxLayout()
            top.addWidget(label(q["text"]), 1)
            box = QComboBox()
            box.addItems(ANSWERS)
            box.setCurrentText(q["default"])
            box.setToolTip(q["help"])
            box.currentTextChanged.connect(lambda _t, qid=q["id"]: self._question_changed(qid))
            top.addWidget(box)
            c.add_layout(top)
            c.add(label(q["help"], "muted"))
            self.answer_boxes[q["id"]] = box

    def _read_answers(self):
        self.answers = {qid: box.currentText() for qid, box in self.answer_boxes.items()}

    def _question_changed(self, qid: str):
        """Change only the ticks this question is about; whatever else was ticked by hand stays."""
        self._read_answers()
        if not self.nodes:
            return
        q = next(x for x in QUESTIONS if x["id"] == qid)
        said = self.answers.get(qid, "No preference")
        usual = ticks(self.items, {})
        newly = None
        self.tree.blockSignals(True)
        for side, wanted in (("yes", said == "Yes"), ("no", said == "No")):
            for f in q[side]:
                node = self.nodes.get("fix-" + f)
                if node is None:
                    continue
                on = usual["fix-" + f] if said == "No preference" else wanted
                node.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
                newly = newly or ("fix-" + f if on else None)
        self.tree.blockSignals(False)
        self._resolve_conflicts(newly)
        self._refresh_setup_button()

    def _fill_setup(self):
        self.items = setup_items(self.summary)
        self.tree.blockSignals(True)
        self.tree.clear()
        self.checks = []
        self.nodes = {}
        if not self.items:
            note = ("This system isn't one linux-surface officially supports, so installs aren't offered here. You can "
                    "still use the Software page, which shows a full warning first."
                    if self.summary["assessment"]["level"] != "supported"
                    else "Everything looks set up already. Press Continue to test that it works.")
            self.detail_title.setText("Nothing needs setting up")
            self.detail_text.setText(note)
            self.detail_flags.setText("")
            self.tree.blockSignals(False)
            return
        start = ticks(self.items, self.answers)
        groups: dict[str, list[dict]] = {}
        for it in self.items:
            groups.setdefault(it["group"], []).append(it)
        order = [g for g in GROUP_ORDER if g in groups] + sorted(g for g in groups if g not in GROUP_ORDER)
        for g in order:
            top = QTreeWidgetItem([g])
            top.setFlags(top.flags() | Qt.ItemFlag.ItemIsAutoTristate | Qt.ItemFlag.ItemIsUserCheckable)
            self.tree.addTopLevelItem(top)
            for it in groups[g]:
                node = QTreeWidgetItem([it["title"] + ("   · restart" if it.get("reboot") else "")])
                node.setFlags(node.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                node.setData(0, Qt.ItemDataRole.UserRole, it["id"])
                node.setCheckState(0, Qt.CheckState.Checked if start[it["id"]] else Qt.CheckState.Unchecked)
                top.addChild(node)
                self.nodes[it["id"]] = node
                self.checks.append((Pick(node), it))
            top.setExpanded(True)
        self.tree.blockSignals(False)
        for c in range(self.tree.topLevelItemCount()):          # parents show their children's state
            self.tree.topLevelItem(c).setCheckState(0, self.tree.topLevelItem(c).checkState(0))
        self._resolve_conflicts(None)
        self.tree.setCurrentItem(self.tree.topLevelItem(0).child(0) if self.tree.topLevelItemCount() else None)
        self._refresh_setup_button()

    @staticmethod
    def _conflicts_of(item_id: str) -> tuple[str, ...]:
        """Ids (as item ids) of the fixes that can't be applied together with this one."""
        from .. import fixes as fixes_mod
        if not item_id.startswith("fix-"):
            return ()
        try:
            return tuple("fix-" + c for c in fixes_mod.get(item_id[4:]).conflicts)
        except Exception:  # noqa: BLE001 - a fix that can't be looked up simply has no known conflicts
            return ()

    def _resolve_conflicts(self, changed: str | None):
        """Two ticked fixes that exclude each other can't both be applied. The one just ticked wins; at the start the
        earlier one in the list does."""
        ticked = [it["id"] for it in self.items if it["id"] in self.nodes and self.nodes[it["id"]].checkState(0)
                  == Qt.CheckState.Checked]

        def clash(a: str, b: str) -> bool:
            return b in self._conflicts_of(a) or a in self._conflicts_of(b)
        if changed in ticked:
            losers = [(o, changed) for o in ticked if o != changed and clash(changed, o)]
        else:
            losers, kept = [], []
            for i in ticked:
                winner = next((k for k in kept if clash(i, k)), None)
                if winner:
                    losers.append((i, winner))
                else:
                    kept.append(i)
        told = []
        self.tree.blockSignals(True)
        for loser, winner in losers:
            self.nodes[loser].setCheckState(0, Qt.CheckState.Unchecked)
            told.append(f"“{_item(self.items, loser)['title']}” was unticked: it can't be used together with "
                        f"“{_item(self.items, winner)['title']}”.")
        self.tree.blockSignals(False)
        self.setup_note.setText(" ".join(told))

    def _on_tree_changed(self, node: QTreeWidgetItem, _col: int):
        item_id = node.data(0, Qt.ItemDataRole.UserRole)
        if item_id and node.checkState(0) == Qt.CheckState.Checked:
            self._resolve_conflicts(item_id)
        self._refresh_setup_button()

    def _show_detail(self, node: QTreeWidgetItem | None):
        item_id = node.data(0, Qt.ItemDataRole.UserRole) if node else None
        if not item_id:
            self.detail_title.setText(node.text(0) if node else "")
            self.detail_text.setText("Tick the whole group, or pick single items." if node else "")
            self.detail_flags.setText("")
            return
        it = _item(self.items, item_id)
        self.detail_title.setText(it["title"])
        self.detail_text.setText(it["why"] + ((" " + it["note"]) if it.get("note") else ""))
        flags = []
        if it.get("reboot") or it["id"] == "update":
            flags.append("Needs a restart to take effect.")
        if it.get("heat"):
            flags.append("Makes the computer hotter and louder when it works hard.")
        if it.get("needed"):
            flags.append("Needed to make this model comfortable to use: ticked for you. Untick it to skip.")
        elif it.get("optional"):
            flags.append("Optional: not ticked unless you asked for it.")
        if it.get("untested"):
            flags.append("Untested: written from a user report, not tried on real hardware yet.")
        clash = [_item(self.items, c)["title"] for c in self._conflicts_of(item_id) if c in self.nodes]
        if clash:
            flags.append("Can't be used together with: " + ", ".join(clash) + ".")
        self.detail_flags.setText("\n".join(flags))

    def _preview(self):
        todo = [it for cb, it in self.checks if cb.isChecked()]
        args = {"fixes": [it["args"]["id"] for it in todo if it["action"] == "apply_fix"],
                "components": [i for it in todo if it["action"] == "install" for i in it["args"]["ids"]]}
        others = [f"Would run: {it['title']}" for it in todo if it["action"] not in ("apply_fix", "install")]
        self.b.call("dry_run", args, ok=lambda lines: notify(self, "Preview", "\n".join(others + lines)),
                    err=lambda m: notify(self, "Preview", m))

    def _refresh_setup_button(self, *_):
        if self.stack.currentIndex() != self.PLAN:
            return
        n = sum(1 for cb, _ in self.checks if cb.isChecked())
        restart = any(cb.isChecked() and (it.get("reboot") or it["id"] == "update") for cb, it in self.checks)
        self.next_btn.setText(f"Set up {n} item{'s' if n != 1 else ''}" if n else "Continue")
        if not self.setup_note.text().startswith("“"):
            self.setup_note.setText(f"{n} selected." + (" A restart is needed afterwards." if restart else "")
                                    + " Everything done is written to a log.")

    # ---------------------------------------------------------------- set up
    def _run_selected(self):
        todo = [it for cb, it in self.checks if cb.isChecked()]
        hot = [it for it in todo if it.get("heat")]
        if hot and not confirm(self, "These make your Surface run hotter",
                               "They make it faster under load, and hotter and louder. Include them?",
                               "\n".join("• " + it["title"] for it in hot), "Include them"):
            todo = [it for it in todo if not it.get("heat")]
        save_resume(None)                                     # a new run replaces whatever an earlier one left
        if not todo:
            self._verify()
            return
        self._start_install(todo)

    def _start_install(self, todo: list[dict]):
        self._queue = sorted(todo, key=lambda it: STEP_ORDER.get(it["action"], 3))
        self.results = []
        self._blocked = False
        self._no_service = False
        self._notes = []
        self.running = True
        self._clear(self.steps_body)
        self.step_rows: dict[str, Row] = {}
        for it in self._queue:
            row = Row(it["title"], "", Pill(*STEP_LOOK["queued"]))
            self.step_rows[it["id"]] = row
            self.steps_body.addWidget(row)
        self.steps_body.addStretch(1)
        self._go(self.INSTALL)
        self._run_next()

    def _set_step(self, it: dict, status: str, msg: str = ""):
        row = self.step_rows.get(it["id"])
        if row:
            row.control.set(*STEP_LOOK[status])
            row.set_desc(msg if status in ("failed", "skipped", "needs_you", "terminal") else "")

    def _run_next(self):
        if self.closed:
            return
        if not self._queue:
            self._install_done()
            return
        it = self._queue.pop(0)
        if self._no_service:
            self._step_end(it, "skipped", "The background service isn't running.")
            return
        if self._blocked and it["action"] in ("install", "apply_updates", "nvidia"):
            self._step_end(it, "skipped", "An earlier step failed.")
            return
        self._set_step(it, "running")
        self.now_text.setText("Now: " + it["title"])
        if it["action"] == "nvidia":                          # has its own review, and a terminal when it must ask
            self.win.install_nvidia(lambda status, msg: self._step_end(it, status, msg))
        elif it["action"] == "install":
            self.b.call("plan_install", {"ids": it["args"]["ids"]}, ok=lambda plan: self._planned(it, plan),
                        err=lambda m: self._run_job(it))
        else:
            self._run_job(it)

    def _planned(self, it: dict, plan: dict):
        plan = plan if isinstance(plan, dict) else {}
        if plan.get("blockers"):
            self._step_end(it, "failed", "\n".join(plan["blockers"]))
            return
        self._notes += plan.get("notes") or []
        self._run_job(it)

    def _run_job(self, it: dict, attempt: int = 0):
        def done(ok, msg):
            if ok:
                self._step_end(it, "done", msg)
            elif msg.startswith(WAITING_PREFIX):
                self._step_end(it, "needs_you", msg[len(WAITING_PREFIX):].replace(APPLY_AGAIN, ""))
            elif msg == BUSY and attempt < 60 and not self.closed:     # the background fixes are still running
                self.now_text.setText("Waiting for another change to finish…")
                QTimer.singleShot(2000, lambda: self.closed or self._run_job(it, attempt + 1))
            else:
                self._step_end(it, "failed", msg)

        def started(res):
            if isinstance(res, dict) and res.get("job"):
                self.b.track(res["job"], self._line, done)
            else:
                done(True, "")
        self.b.call(it["action"], it["args"], ok=started, err=lambda m: done(False, m))

    def _line(self, line: str):
        self.log.add(line)
        text = line.strip()
        if text:
            self.now_text.setText("Now: " + (text if len(text) < 100 else text[:97] + "…"))

    def _step_end(self, it: dict, status: str, msg: str):
        self.results.append((it, status, msg))
        self._set_step(it, status, msg)
        if status == "failed":
            errorlog.record(f"setup: {it['title']}", msg, level="warning")
            if it["action"] in BLOCKING:
                self._blocked = True
            if msg.startswith(NOT_RUNNING):                 # nothing after this can work either
                self._no_service = True
        QTimer.singleShot(0, self._run_next)

    def _install_done(self):
        self.running = False
        self.now_text.setText("")
        if any(status == "done" for _, status, _ in self.results):   # setup happened: the daily fixes may start
            self.b.call("finish_setup", ok=lambda _: None, err=lambda m: None)
        earlier = [(s, s.get("status", "done"), s.get("msg", "")) for s in (self.resume or {}).get("steps", [])
                   if s.get("status") != "needs_you"]
        if restart_needed(self.results):
            self._ask_restart(earlier + self.results)
        else:
            self.results = earlier + self.results
            self._verify()

    # ---------------------------------------------------------------- restart
    def _ask_restart(self, results):
        save_resume({"boot": boot_id(), "tries": (self.resume or {}).get("tries", 0),
                     "steps": [{**_keep(it), "status": status, "msg": msg[:600]} for it, status, msg in results]})
        self.restarting = True
        self.results = results
        self._go(self.FINISH)
        self.finish_title.setText("Restart to finish")
        body = self.finish_body
        self._clear(body)
        done = Card("So far")
        for it, status, msg in results:
            done.add(Row(it["title"], msg if status in ("failed", "terminal") else "", Pill(*STEP_LOOK[status])))
        body.addWidget(done)
        notes = self._start_up_notes(results)
        if notes:
            n = Card("At the next start-up")
            for text in notes:
                n.add(label(text))
            body.addWidget(n)
        body.addWidget(label("Save your work, then restart. Surface Companion opens again by itself, finishes what is "
                             "left and tests your Surface.", "muted"))
        body.addStretch(1)
        self.next_btn.setText("Restart now")
        self.later_btn.setVisible(True)
        self.next_btn.setDefault(False)                       # a restart takes a deliberate click
        self.next_btn.setAutoDefault(False)
        self.setFocus()

    def _start_up_notes(self, results) -> list[str]:
        """What the person has to do, or watch for, while the computer starts."""
        notes = list(dict.fromkeys(m for _, status, m in results if status == "needs_you" and m))
        enabled = (self.summary.get("system") or {}).get("secure_boot") == "enabled"
        if enabled and any(it["action"] == "install" and "secureboot" in it.get("args", {}).get("ids", [])
                           and status == "done" for it, status, _ in results):
            notes.append(MOK_NOTE)
        notes += [n for n in dict.fromkeys(self._notes) if "bootloader" in n.lower()]
        if any(status == "terminal" for _, status, _ in results):
            notes.insert(0, "Wait until the terminal says it has finished before you restart.")
        return notes

    def _restart(self):
        if confirm(self, "Restart now?", "Save your work first. Surface Companion carries on after the restart.", "",
                   "Restart"):
            r = sysfs.run(["systemctl", "reboot"], timeout=30)
            if r.returncode:
                notify(self, "Couldn't restart", "Please restart from your system menu. Setup carries on afterwards.")

    def _continue_setup(self):
        """After the restart: run what was waiting, then test everything."""
        steps = self.resume.get("steps", [])
        save_resume({**self.resume, "tries": self.resume.get("tries", 0) + 1,
                     "boot": boot_id()})                  # a crash here must not loop: once per start-up
        self.resume = load_resume() or self.resume
        pending = [s for s in steps if s.get("status") == "needs_you"]
        if pending:
            self._start_install([_keep(s) for s in pending])
        else:
            self.results = [(s, s.get("status", "done"), s.get("msg", "")) for s in steps]
            self._verify()

    # ---------------------------------------------------------------- proof
    def _verify(self):
        save_resume(None)
        prefs.put("firstrun_done", True)            # setup is over; closing during the checks must not start it again
        self.restarting = False
        self._go(self.FINISH)
        self.next_btn.setEnabled(False)
        self.finish_title.setText("Checking that everything works")
        self._clear(self.finish_body)
        self.verify_bar = QProgressBar()
        self.verify_bar.setRange(0, len(systemtest.check_ids()))
        self.verify_bar.setTextVisible(False)
        self.finish_body.addWidget(self.verify_bar)
        self.finish_body.addStretch(1)
        self.checked = {}
        self.b.call("get_state", ok=self._checks_from, err=lambda m: self._checks_from(None))

    def _checks_from(self, state: dict | None):
        self.device = (state or {}).get("device") or self.summary.get("dev") or {}
        self._next_check(systemtest.check_ids(), 0)

    def _next_check(self, ids: list[str], i: int):
        if self.closed:
            return
        if i >= len(ids):
            self._show_proof()
            return

        def got(res):
            if self.closed:
                return
            if isinstance(res, dict) and res.get("id") and res.get("status"):
                res = {**res, "detail": res.get("detail") or ""}
                if res["id"] == "input":             # a keyboard switched off in KDE is only visible from here
                    res = inputswitch.annotate(res, getattr(self.win, "inputs_off", None))
                self.checked[res["id"]] = res
            self.verify_bar.setValue(i + 1)
            self._next_check(ids, i + 1)
        self.b.call("run_test", {"id": ids[i]}, ok=got, err=lambda m: self._next_check(ids, i + 1))

    def _dev(self) -> Device:
        return Device(**{k: v for k, v in (self.device or {}).items() if k in Device.__dataclass_fields__})

    def _show_proof(self):
        try:
            self._fill_proof()
        except Exception as e:  # noqa: BLE001 - the last page must always have its Finish button
            errorlog.record("window: first start", exc=e)
            self.finish_title.setText("Setup finished, but the results couldn't be shown")
        self.next_btn.setText("Finish")
        self.next_btn.setEnabled(True)

    def _fill_proof(self):
        dev = self._dev()
        answers = guided.load_answers(dev.model)
        sc = parity.score(dev, self.checked, answers)
        rows = sc["rows"]
        bad = [r for r in rows if r["status"] in ("fail", "warn")]
        good = [r for r in rows if r["status"] == "pass"]
        unknown = [r for r in rows if r["status"] == "untested"]
        failed_steps = [(it, msg) for it, status, msg in self.results if status == "failed"]
        n = len(bad) + len(failed_steps)
        if not self.checked:
            self.finish_title.setText("Setup finished, but nothing could be tested")
        else:
            self.finish_title.setText("Everything that was checked works" if not n
                                      else f"{n} thing{'s' if n != 1 else ''} need{'s' if n == 1 else ''} attention")
        body = self.finish_body
        self._clear(body)
        if failed_steps:
            c = Card("Setup steps that failed")
            for it, msg in failed_steps:
                c.add(Row(it["title"], msg, Pill("Failed", "bad")))
            body.addWidget(c)
        if bad:
            c = Card("Needs attention")
            for r in bad:
                c.add(Row(r["title"], r["why"], Pill("Doesn't work" if r["status"] == "fail" else "Warning",
                                                     "bad" if r["status"] == "fail" else "warn")))
            body.addWidget(c)
        if good:
            c = Card("Working")
            for r in good:
                c.add(Row(r["title"], "", Pill("Works", "good")))
            body.addWidget(c)
        asks = [r for r in unknown if r["ask"]]
        if asks:
            c = Card("Only you can check these")
            c.add(label(", ".join(r["title"] for r in asks[:6]) + ("…" if len(asks) > 6 else ""), "muted"))
            self.guided_btn = button("Check them with me", "primary", self._guided)
            c.add(self.guided_btn)
            body.addWidget(c)
        t = Card("Take a quick tour?")
        t.add(label("A one-minute walk through each part of the app.", "muted"))
        self.tour_btn = button("Start the tour", on_click=self._finish_with_tour)
        t.add(self.tour_btn)
        body.addWidget(t)
        body.addStretch(1)

    def _guided(self):
        dev = self._dev()
        dlg = guided.GuidedCheck(self, parity.questions(dev, self.checked), guided.load_answers(dev.model),
                                 lambda item, value: guided.save_answer(dev.model, item, value),
                                 tools=guided.default_tools(self, self.b, dev.family),
                                 helpers=guided.default_helpers(self.b))
        dlg.exec()
        self._show_proof()


# ------------------------------------------------------------------------------------------ guided tour

def tour_steps(win) -> list[dict]:
    steps = [
        {"target": "overview", "title": "Home",
         "text": "Your device at a glance: brightness, performance mode, temperature, battery, and anything that needs "
                 "attention."},
        {"target": "display", "title": "Display and keyboard",
         "text": "Screen brightness, and the keyboard backlight if your model has one."},
        {"target": "performance", "title": "Performance and thermals",
         "text": "Choose how hard your Surface works: quieter and cooler, or faster and hotter. The Advanced view adds "
                 "live temperatures, fan speed and CPU, graphics and memory clock speeds."},
        {"target": "sleep", "title": "Power and sleep",
         "text": "Lid behaviour, sleep, battery health and a charge limit where your model supports it."},
    ]
    if win.nav["book"].isVisible():
        steps.append({"target": "book", "title": "Surface Book",
                      "text": "Detach the screen safely and manage the discrete GPU."})
    steps += [
        {"target": "pen", "title": "Touch and pen",
         "text": "See whether touch and the pen are detected, and restart the touch service if they stop working."},
        {"target": "camera", "title": "Cameras",
         "text": "What camera hardware you have and whether its drivers are in place. Advanced view lists community "
                 "drivers, behind a clear warning."},
        {"target": "fixes", "title": "Fixes",
         "text": "Known workarounds from the linux-surface project, filtered to your model. Every fix can be undone."},
        {"target": "test", "title": "System test",
         "text": "Check that everything works: automatic health checks, plus hands-on tests for the keyboard, mouse, "
                 "speakers, ports, camera and detach. Copy the report for a bug report."},
        {"target": "software", "title": "Software and updates",
         "text": "Install and update the Surface kernel and drivers. New releases show up here."},
        {"target": "@mode", "title": "Simple or Advanced",
         "text": "Simple shows the essentials. Advanced adds history graphs, every sensor, clock speeds, and more fixes. "
                 "Switch here any time."},
        {"target": "@help", "title": "Come back any time",
         "text": "Reopen the setup or this tour from here."},
    ]
    if getattr(win, "tray", None):
        steps.append({"target": "@center", "title": "Tray icon",
                      "text": "The tray icon switches performance modes in one click. Closing the window keeps the app "
                              "running there."})
    return steps


class Tour(QFrame):
    """A callout card that walks through the app, highlighting the sidebar entry it is talking about."""
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setObjectName("tourcard")
        self.setFixedWidth(340)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(8)
        self.count = label("", "muted")
        self.title = label("", "h2")
        self.text = label("")
        lay.addWidget(self.count)
        lay.addWidget(self.title)
        lay.addWidget(self.text)
        row = QHBoxLayout()
        self.skip = button("Skip tour", "link", self.end)
        self.back = button("Back", on_click=lambda: self.show_step(self.i - 1))
        self.nxt = button("Next", "primary", lambda: self.show_step(self.i + 1))
        row.addWidget(self.skip)
        row.addStretch(1)
        row.addWidget(self.back)
        row.addWidget(self.nxt)
        lay.addLayout(row)
        self.steps: list[dict] = []
        self.i = 0
        self.hide()

    def start(self):
        self.steps = tour_steps(self.win)
        self.show_step(0)

    def _target_widget(self, key):
        if key == "@mode":
            return self.win.mode_box
        if key == "@help":
            return self.win.help_btn
        return self.win.nav.get(key)

    def _clear_highlight(self):
        for w in list(self.win.nav.values()) + [self.win.mode_box, self.win.help_btn]:
            if w.property("tour"):
                w.setProperty("tour", False)
                w.style().unpolish(w)
                w.style().polish(w)

    def show_step(self, i: int):
        if i >= len(self.steps):
            self.end()
            return
        self.i = max(0, i)
        st = self.steps[self.i]
        self._clear_highlight()
        key = st["target"]
        if key in self.win.pages:
            self.win.goto(key)
        w = self._target_widget(key)
        if w is not None and key != "@center":
            w.setProperty("tour", True)
            w.style().unpolish(w)
            w.style().polish(w)
        self.count.setText(f"{self.i + 1} of {len(self.steps)}")
        self.title.setText(st["title"])
        self.text.setText(st["text"])
        self.back.setEnabled(self.i > 0)
        self.nxt.setText("Done" if self.i == len(self.steps) - 1 else "Next")
        self.adjustSize()
        if w is not None and key != "@center":
            p = w.mapTo(self.win, QPoint(0, 0))
            x = p.x() + w.width() + 14
            y = min(max(8, p.y() - 6), self.win.height() - self.height() - 8)
        else:
            x = (self.win.width() - self.width()) // 2
            y = (self.win.height() - self.height()) // 2
        self.move(x, y)
        self.show()
        self.raise_()

    def end(self):
        self._clear_highlight()
        self.hide()
        prefs.put("tour_done", True)
