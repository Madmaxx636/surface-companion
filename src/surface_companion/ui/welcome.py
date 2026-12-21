"""First-run setup: scan the device, show what was found, offer to set things up, then a guided tour."""
from __future__ import annotations

import json

from PyQt6.QtCore import QPoint, QTimer, Qt
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QProgressBar, QScrollArea,
                             QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from . import prefs, theme
from .dialogs import ask_step, confirm, notify
from .widgets import Card, Pill, Row, button, label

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
        verdict = f"Update available: {kn['installed']} → {kn['available']}."
    elif kn.get("installed"):
        verdict = "You have the newest kernel from the repository."
    elif kn.get("available"):
        verdict = f"Not installed. Version {kn['available']} is available from the repository."
    elif not kn.get("repo") and kn.get("latest_release"):
        verdict = (f"Not installed, and this system can't see the repository yet. The newest release is "
                   f"{kn['latest_release']}.")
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
# Both CPU-limit fixes make the machine hotter, so the wizard always asks before each one, even though they are ticked.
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
            items.append({"id": "install", "title": "Install the Surface kernel, touch support and tools",
                          "why": ", ".join(comps[i].get("title", i) for i in ids) + ".",
                          "action": "install", "args": {"ids": ids, "accept_unsupported": False}})
    gpu = (s.get("book") or {}).get("dgpu")
    if can and gpu and gpu.get("driver") != "nvidia":
        items.append({"id": "nvidia", "title": "Install the NVIDIA driver",
                      "why": "For the separate graphics chip. You see the exact packages before anything is installed.",
                      "action": "nvidia", "args": {}})
    if can and s["updates"]:
        items.append({"id": "update", "title": f"Update {len(s['updates'])} Surface package"
                      + ("s" if len(s["updates"]) != 1 else ""),
                      "why": ", ".join(u["name"] for u in s["updates"][:4]) + ("…" if len(s["updates"]) > 4 else ""),
                      "action": "apply_updates", "args": {"pkgs": [u["name"] for u in s["updates"]]}})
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


class WelcomeWizard(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win, self.b = win, win.backend
        self.data: dict = {}
        self.summary: dict = {}
        self.items: list[dict] = []
        self.checks: list[tuple[QCheckBox, dict]] = []
        self.want_tour = False
        self.questions: list[dict] = []
        self.setWindowTitle("Welcome to Surface Companion")
        self.setMinimumSize(740, 600)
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
        self.back_btn = button("Back", on_click=lambda: self._back())
        self.next_btn = button("Next", "primary", self._next)
        self.nav.addWidget(self.skip_btn)
        self.nav.addStretch(1)
        self.nav.addWidget(self.back_btn)
        self.nav.addWidget(self.next_btn)
        outer.addLayout(self.nav)
        self._build_welcome()
        self._build_scan()
        self._build_results()
        self._build_questions()
        self._build_setup()
        self._build_done()
        self._go(0)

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

    def _scroll_page(self, title, sub=""):
        lay = self._page(title, sub)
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
        lay = self._page("Welcome", "Surface Companion controls and fixes your Surface on Linux. It works the same on "
                                    "any desktop.")
        c = Card("Let's get you set up")
        for t in ("Scan your device and see exactly what you have",
                  "See which linux-surface kernel is available for it",
                  "Find the fixes that apply to your model",
                  "Ask a few questions (wake from the keyboard or lid, hibernation, swap) and tick what you want",
                  "Take a short tour of the app"):
            c.add(label("•  " + t))
        c.add(label("Nothing is changed during the scan. You choose what to set up afterwards.", "muted"))
        lay.addWidget(c)
        lay.addStretch(1)

    def _build_scan(self):
        lay = self._page("Scanning your Surface", "This takes a few seconds. Checking for updates needs the network.")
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

    def _build_results(self):
        self.results_body = self._scroll_page("Here's what we found")

    def _build_questions(self):
        self.questions_body = self._scroll_page("A few questions", "Your answers choose what is ticked on the next page. "
                                                "Nothing is changed yet, and you can tick or untick anything after.")
        self.answers: dict[str, str] = {}
        self.answer_boxes: dict[str, QComboBox] = {}

    def _build_setup(self):
        lay = self._page("Customize", "Tick what you want. Click a line to read what it does. The Surface software "
                                      "comes first; the rest is comfort and tuning for your model.")
        row = QHBoxLayout()
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(18)
        self.tree.setMinimumWidth(300)
        self.tree.itemChanged.connect(self._on_tree_changed)
        self.tree.currentItemChanged.connect(lambda cur, _prev: self._show_detail(cur))
        row.addWidget(self.tree, 3)
        side = Card()
        self.detail_title = label("", "h2")
        self.detail_title.setWordWrap(True)
        self.detail_text = label("", "muted")
        self.detail_text.setWordWrap(True)
        self.detail_flags = label("")
        self.detail_flags.setWordWrap(True)
        side.add(self.detail_title)
        side.add(self.detail_text)
        side.add(self.detail_flags)
        side.lay.addStretch(1)
        row.addWidget(side, 2)
        lay.addLayout(row, 1)
        self.setup_note = label("", "muted")
        self.setup_note.setWordWrap(True)
        lay.addWidget(self.setup_note)
        lay.addWidget(button("Preview without changing anything", "link", self._preview), 0, Qt.AlignmentFlag.AlignLeft)
        self.checks: list[tuple[Pick, dict]] = []

    def _build_done(self):
        lay = self._page("You're all set")
        self.done_text = label("")
        lay.addWidget(self.done_text)
        c = Card("Take a quick tour?")
        c.add(label("A one-minute walk through each part of the app, including the Simple and Advanced views.", "muted"))
        self.tour_btn = button("Start the tour", "primary", self._finish_with_tour)
        c.add(self.tour_btn)
        lay.addWidget(c)
        lay.addStretch(1)

    # ---------------------------------------------------------------- flow
    def _go(self, i: int):
        i = max(0, min(self.stack.count() - 1, i))
        self.stack.setCurrentIndex(i)
        names = ["Welcome", "Scan", "Results", "Questions", "Customize", "Done"]
        self.dots.setText("   ›   ".join(f"<b>{n}</b>" if k == i else n for k, n in enumerate(names)))
        self.dots.setTextFormat(Qt.TextFormat.RichText)
        self.back_btn.setVisible(i in (2, 3, 4, 5))
        self.skip_btn.setVisible(i < 5)
        self.next_btn.setEnabled(True)
        self.next_btn.setText({0: "Scan my Surface", 1: "Scanning…", 2: "Next", 3: "Next", 4: "Set up selected",
                               5: "Finish"}[i])
        if i == 1:
            self.next_btn.setEnabled(False)
            self.back_btn.setVisible(False)
            self._start_scan()
        if i == 4:
            self._refresh_setup_button()

    def _next(self):
        i = self.stack.currentIndex()
        if i == 2 and not self.questions:
            self._go(4)
        elif i == 3:
            self._read_answers()
            self._fill_setup()
            self._go(4)
        elif i == 4:
            self._run_selected()
        elif i == 5:
            self._finish()
        else:
            self._go(i + 1)

    def _back(self):
        i = self.stack.currentIndex()
        self._go(2 if (i == 4 and not self.questions) else i - 1)

    def _skip(self):
        if confirm(self, "Skip setup?", "You can run setup again any time from “Setup and tour…” at the bottom left.",
                   "", "Skip"):
            self._finish()

    def _finish(self):
        prefs.put("firstrun_done", True)
        self.accept()

    def _finish_with_tour(self):
        self.want_tour = True
        self._finish()

    def reject(self):
        prefs.put("firstrun_done", True)       # closing the window counts as seen; it can be reopened from the menu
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
            if ok and payload is not None:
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
                    res = json.loads(msg)
                    n = len(res["updates"])
                    finish(True, res, f"{n} available" if n else "up to date")
                else:
                    finish(False, {"updates": [], "warnings": [msg]}, "couldn't check")
            self.b.call(action, ok=lambda r: self.b.track(r["job"], lambda l: None, job_done) if isinstance(r, dict) and "job" in r
                        else finish(False, None, "needs the background service"),
                        err=lambda m: finish(False, None, "needs the background service"))
            return
        self.b.call(action, ok=lambda r: finish(True, r, self._note(key, r)), err=lambda m: finish(False, None, "unavailable"))

    @staticmethod
    def _note(key, r):
        if key == "state":
            return r["device"]["model"]
        if key == "kernel":
            return r.get("available") or r.get("latest_release") or ""
        if key == "fixes":
            n = len([f for f in r if f["level"] == "recommended" and f["status"] == "available"])
            return f"{n} recommended" if n else "none needed"
        return ""

    def _scan_done(self):
        self.summary = summarize(self.data)
        self._fill_results()
        self.items = setup_items(self.summary)
        self._fill_questions()
        self._fill_setup()
        self.next_btn.setEnabled(True)
        QTimer.singleShot(350, lambda: self._go(2))

    # ---------------------------------------------------------------- results
    def _clear(self, lay):
        while lay.count():
            w = lay.takeAt(0).widget()
            if w:
                w.deleteLater()

    def _fill_results(self):
        s = self.summary
        lay = self.results_body
        self._clear(lay)
        d, sysd = s["dev"], s["system"]
        c = Card("Your device")
        c.add(label(d.get("model") or "Unknown device", "h2"))
        bits = [s["distro"].get("name", ""), f"kernel {d.get('kernel', '')}",
                {"intel": "Intel CPU", "amd": "AMD CPU"}.get(d.get("cpu_vendor"), "")]
        if s.get("memory_mb"):
            bits.append(f"{s['memory_mb'] / 1024:.0f} GB memory")
        c.add(label(" · ".join(b for b in bits if b), "muted"))
        sb = sysd.get("secure_boot", "unknown")
        c.add(Row("Secure Boot", "", Pill(sb.title(), "good" if sb == "enabled" else "muted")))
        if not d.get("is_surface"):
            c.add(label("This doesn't look like a Surface device, so some features will be missing.", "muted"))
        lay.addWidget(c)

        k = Card("Surface kernel")
        kn = s["kernel"]
        k.add(Row("Running now", kn.get("running", ""), Pill("linux-surface" if kn.get("running_is_surface") else "Standard kernel",
                                                             "good" if kn.get("running_is_surface") else "muted")))
        k.add(Row("Installed", "", Pill(kn.get("installed") or "None", "good" if kn.get("installed") else "muted")))
        k.add(Row("Available from the repository", "", Pill(kn.get("available") or ("Repository not set up" if not kn.get("repo") else "Unknown"),
                                                            "accent" if kn.get("available") else "muted")))
        if kn.get("latest_release"):
            k.add(Row("Newest linux-surface release", "", Pill(kn["latest_release"], "accent")))
        k.add(label(s["verdict"]))
        if s["assessment"]["level"] != "supported":
            k.add(label("<b>Note:</b> " + " ".join(s["assessment"]["reasons"][:1]), "muted"))
        lay.addWidget(k)

        f = Card("What your Surface can do here")
        for name, ok in s["features"]:
            f.add(Row(name, "", Pill("Found" if ok else "Not found", "good" if ok else "muted")))
        lay.addWidget(f)

        x = Card("Fixes")
        rec, opt = s["recommended_fixes"], s["optional_fixes"]
        if rec:
            x.add(label(f"{len(rec)} recommended for your model:"))
            for fx in rec:
                x.add(label("•  " + fx["title"]))
        else:
            x.add(label("No recommended fixes for your model.", "muted"))
        if opt:
            x.add(label(f"{len(opt)} more optional fix{'es' if len(opt) != 1 else ''} are in the Advanced view.", "muted"))
        lay.addWidget(x)
        lay.addStretch(1)

    # ---------------------------------------------------------------- questions
    def _fill_questions(self):
        self._clear(self.questions_body)
        self.answer_boxes = {}
        self.questions = questions_for(self.items)
        if not self.questions:
            return
        for q in self.questions:
            c = Card()
            top = QHBoxLayout()
            top.addWidget(label(q["text"]), 1)
            box = QComboBox()
            box.addItems(ANSWERS)
            box.setCurrentText(q["default"])
            top.addWidget(box)
            c.add_layout(top)
            c.add(label(q["help"], "muted"))
            self.questions_body.addWidget(c)
            self.answer_boxes[q["id"]] = box
        self.questions_body.addStretch(1)

    def _read_answers(self):
        self.answers = {qid: box.currentText() for qid, box in self.answer_boxes.items()}

    # ---------------------------------------------------------------- customize
    def _fill_setup(self):
        self.items = setup_items(self.summary)
        self.tree.blockSignals(True)
        self.tree.clear()
        self.checks = []
        self.nodes: dict[str, QTreeWidgetItem] = {}
        if not self.items:
            note = ("This system isn't one linux-surface officially supports, so installs aren't offered here. You can "
                    "still use the Software page, which shows a full warning first."
                    if self.summary["assessment"]["level"] != "supported"
                    else "Everything looks good. You can change anything later from the app.")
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
        if it.get("reboot") or it["id"] in ("install", "update"):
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
        if self.stack.currentIndex() != 4:
            return
        n = sum(1 for cb, _ in self.checks if cb.isChecked())
        restart = any(cb.isChecked() and (it.get("reboot") or it["id"] in ("install", "update")) for cb, it in self.checks)
        self.next_btn.setText(f"Set up {n} selected" if self.checks and n else "Continue")
        if not self.setup_note.text().startswith("“"):
            self.setup_note.setText(f"{n} selected." + (" A restart is needed afterwards." if restart else "")
                                    + " You're asked before each step, and everything done is written to a log.")

    def _run_selected(self):
        todo = [it for cb, it in self.checks if cb.isChecked()]
        if not todo:
            self._go(5)
            self._fill_done([])
            return
        results, everything = [], False
        for it in todo:
            if not everything or it.get("optional") or it.get("heat"):     # "Apply all" never covers an opt-in or hot step
                answer = ask_step(self, it["title"], it["why"])
                if answer == "stop":
                    break
                if answer == "skip":
                    continue
                everything = everything or (answer == "all" and not it.get("optional") and not it.get("heat"))
            if it["action"] == "nvidia":
                self.win.install_nvidia()          # has its own confirmation, and a terminal when it must ask things
                continue
            self.win.run_job(it["title"], it["action"], it["args"], lambda ok, m, it=it: results.append((it, ok, m)))
            if results and not results[-1][1] and it["action"] != "apply_fix":   # a failed install may be needed by the next step
                break
        if any(ok for _, ok, _ in results):          # setup has happened: the daily background fixes may start
            self.b.call("finish_setup", ok=lambda _: None, err=lambda m: None)
        self._fill_done(results)
        self._go(5)

    def _fill_done(self, results):
        if not results:
            self.done_text.setText("Nothing was changed. You can set things up any time from the app.")
            return
        ok = [r for r in results if r[1]]
        bad = [r for r in results if not r[1]]
        lines = [f"✓ {r[0]['title']}" for r in ok] + [f"✗ {r[0]['title']}: {r[2]}" for r in bad]
        extra = ""
        if any(r[0]["id"] in ("install", "update") for r in ok):
            extra = ("\n\nRestart your Surface to start the new kernel, and choose it in the boot menu if it isn't "
                     "picked automatically.")
        self.done_text.setText("\n".join(lines) + extra)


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
