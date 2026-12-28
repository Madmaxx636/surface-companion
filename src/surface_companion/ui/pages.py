from __future__ import annotations

import subprocess
import time
from pathlib import Path

from PyQt6.QtCore import QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel,
                             QLineEdit, QProgressBar, QScrollArea, QVBoxLayout, QWidget)

from .. import fixes as fixes_mod
from ..fixes.base import Ctx
from ..device import Device
from ..pkg import community, distro as dist, installmedia, isofetch, usbkit
from .dialogs import ChangelogDialog, confirm, confirm_risk, notify
from . import prefs
from .. import changelog, errorlog, handson as hands, updates
from ..hw import inputswitch, ram, throttle
from .widgets import (Banner, Card, ChoiceGroup, Collapsible, Pill, Row, SliderRow, Sparkline, Toggle, button, label, separator)


class Page(QWidget):
    key = ""
    title = ""
    subtitle = ""

    def __init__(self, win):
        super().__init__()
        self.setObjectName("page")
        self.win, self.b = win, win.backend
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        inner = QWidget()
        scroll.setWidget(inner)
        self.body = QVBoxLayout(inner)
        self.body.setContentsMargins(32, 28, 32, 28)
        self.body.setSpacing(14)
        self.body.addWidget(label(self.title, "h1"))
        if self.subtitle:
            self.body.addWidget(label(self.subtitle, "muted"))
        self.build()
        self.body.addStretch(1)

    def build(self): ...
    def update_state(self, st: dict): ...
    def on_show(self): ...
    def mode_changed(self): ...        # Simple/Advanced was switched; pages with dynamic content refresh here

    def adv(self, w):
        """Mark a widget as Advanced-only (hidden in Simple view)."""
        self.win.register(w, advanced_only=True)
        return w

    def simple(self, w):
        """Mark a widget as Simple-only (hidden in Advanced view)."""
        self.win.register(w, simple_only=True)
        return w

    def act(self, action, args=None, ok=None):
        def done(res):
            self.win.refresh()
            if ok:
                ok(res)
        self.b.call(action, args, ok=done, err=self.win.toast)


# ------------------------------------------------------------------------------------------ thermal panel

def _tone(celsius: float, crit: float | None) -> str:
    hot = (crit - 5) if crit else 95
    warm = (crit - 20) if crit else 80
    return "bad" if celsius >= hot else "warn" if celsius >= warm else "text"


class _Meter(QWidget):
    """label ... value, with a sparkline underneath."""
    def __init__(self, label_text: str, color: str = "accent", span: float = 10):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        top = QHBoxLayout()
        self.name = QLabel(label_text)
        self.value = QLabel("")
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight)
        top.addWidget(self.name, 1)
        top.addWidget(self.value)
        lay.addLayout(top)
        self.spark = Sparkline(span, color)
        lay.addWidget(self.spark)

    def set(self, text: str, history, tone: str = "text"):
        from . import theme
        self.value.setText(text)
        col = theme.colors().get(tone, theme.colors()["text"])
        self.value.setStyleSheet(f"color: {col}; font-weight: 600;")
        self.spark.set_values(history)


class ThermalPanel(QWidget):
    """Temperatures, fan speed and throttling with a few minutes of history."""
    def __init__(self, win, compact: bool = False):
        super().__init__()
        self.win, self.compact = win, compact
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(8)
        self.meters: dict[str, _Meter] = {}
        self.note = label("", "muted")
        self.all_btn = button("Show all sensors", on_click=self._toggle_all)
        self.all_text = label("", "muted")
        self.all_text.setVisible(False)
        self._all = False
        if not compact:
            self.lay.addWidget(self.note)
            self.lay.addWidget(self.all_btn, 0, Qt.AlignmentFlag.AlignLeft)
            self.lay.addWidget(self.all_text)

    def _toggle_all(self):
        self._all = not self._all
        self.all_text.setVisible(self._all)
        self.all_btn.setText("Hide all sensors" if self._all else "Show all sensors")

    def _meter(self, key: str, title: str, color: str, span: float) -> _Meter:
        m = self.meters.get(key)
        if m is None:
            m = self.meters[key] = _Meter(title, color, span)
            self.lay.insertWidget(len(self.meters) - 1, m)
        return m

    def update_state(self, th: dict):
        h = self.win.history
        live = set()
        for t in th["temps"]:
            key = "t:" + t["label"]
            live.add(key)
            self._meter(key, t["label"], "accent", 12).set(f"{t['celsius']:.0f} °C", h.get(key, ()),
                                                           _tone(t["celsius"], t.get("crit")))
        for f in th["fans"]:
            key = "f:" + f["label"]
            live.add(key)
            self._meter(key, f["label"] + " speed", "good", 800).set(f"{f['rpm']} RPM", h.get(key, ()))
        for f in th["fan_levels"]:
            key = "l:" + f["label"]
            live.add(key)
            self._meter(key, "Fan level", "good", 2).set(f"{f['level']} of {f['max']}", h.get(key, ()))
        thr = th["throttle"]
        live.add("thr")
        self._meter("thr", "CPU thermal throttling", "warn", 2).set(
            "None" if thr["level"] == 0 else f"Level {thr['level']} of {thr['max']}", h.get("thr", ()),
            "warn" if thr["level"] else "good")
        for k in [k for k in self.meters if k not in live]:
            self.meters.pop(k).deleteLater()
        if not self.compact:
            if th["fans"]:
                self.note.setText("Fan speed comes from the kernel's hardware monitor.")
            elif th["fan_levels"]:
                self.note.setText("This device reports a fan level, not RPM.")
            else:
                self.note.setText("This device doesn't report fan speed to Linux, so there is nothing to show. "
                                  "Fans are run by the embedded controller; the performance profile changes how "
                                  "hard it cools.")
            self.all_text.setText("\n".join(f"{s['label']}: {s['celsius']:.0f} °C" for s in th["all_sensors"]))
            self.all_btn.setVisible(bool(th["all_sensors"]))


class ClocksPanel(QWidget):
    """CPU, graphics and memory clock speeds with history, plus memory use."""
    def __init__(self, win, compact: bool = False):
        super().__init__()
        self.win, self.compact = win, compact
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.cpu = _Meter("CPU clock", "accent", 800)
        self.gpu = _Meter("Graphics clock", "good", 200)
        self.mem = _Meter("Memory in use", "warn", 1000)
        for m in (self.cpu, self.gpu, self.mem):
            lay.addWidget(m)
        self.detail = label("", "muted")
        lay.addWidget(self.detail)

    @staticmethod
    def _ghz(mhz: float) -> str:
        return f"{mhz / 1000:.2f} GHz" if mhz >= 1000 else f"{mhz:.0f} MHz"

    def update_state(self, ck: dict):
        h = self.win.history
        c, g, m = ck.get("cpu"), ck.get("gpu"), ck.get("memory") or {}
        self.cpu.setVisible(bool(c))
        if c:
            self.cpu.set(self._ghz(c["avg_mhz"]), h.get("c:cpu", ()))
        self.gpu.setVisible(bool(g))
        if g:
            self.gpu.set(f"{g['mhz']} MHz", h.get("c:gpu", ()))
        self.mem.setVisible(bool(m.get("total_mb")))
        if m.get("total_mb"):
            self.mem.set(f"{m['used_mb'] / 1024:.1f} of {m['total_mb'] / 1024:.1f} GB", h.get("c:mem", ()))
        lines = []
        if c:
            lines.append(f"CPU: busiest core {self._ghz(c['max_mhz'])}, slowest {self._ghz(c['min_mhz'])}"
                         + (f", limit {self._ghz(c['cap_mhz'])}" if c.get("cap_mhz") else "")
                         + (f" · governor {c['governor']}" if c.get("governor") else "")
                         + (f" · bias {c['epp']}" if c.get("epp") else ""))
        if g and g.get("max_mhz"):
            lines.append(f"Graphics: up to {g['max_mhz']} MHz")
        sp = m.get("speed")
        if sp:
            kind = (sp.get("type") or "Memory")
            lines.append(f"Memory: {kind} at {sp['configured_mts']} MT/s (the speed the firmware set at boot; Linux "
                         "can't read a live memory clock)")
        elif m.get("total_mb"):
            lines.append("Memory speed needs the background service to read.")
        if m.get("swap_total_mb"):
            lines.append(f"Swap: {m['swap_used_mb']} of {m['swap_total_mb']} MB used")
        self.detail.setText("\n".join(lines))


def _simple_thermal_line(th: dict) -> str:
    cpu = next((t for t in th["temps"] if t["label"] == "CPU"), None) or (th["temps"][0] if th["temps"] else None)
    bits = []
    if cpu:
        state = "hot" if cpu["celsius"] >= 85 else "warm" if cpu["celsius"] >= 70 else "cool"
        bits.append(f"{cpu['label']} {cpu['celsius']:.0f} °C ({state})")
    if th["fans"]:
        bits.append(f"fan {th['fans'][0]['rpm']} RPM")
    if th["throttle"]["level"]:
        bits.append("slowed down by heat")
    return " · ".join(bits) or "No temperature sensors found."


# ------------------------------------------------------------------------------------------ overview

def _battery_lines(bat: dict) -> list[str]:
    """One line per battery when the device has more than one (Surface Book: screen and keyboard base)."""
    bs = bat.get("batteries") or []
    if len(bs) < 2:
        return []
    out = ["Batteries:"]
    for b in bs:
        bits = [f"{b['name']}: {b['percent']}% · {b['status']}"]
        if b.get("health_percent"):
            bits.append(f"health {b['health_percent']}%")
        if b.get("cycles"):
            bits.append(f"{b['cycles']} cycles")
        out.append("  " + " · ".join(bits))
    return out


class OverviewPage(Page):
    key, title = "overview", "Home"

    def build(self):
        self.banners = QVBoxLayout()
        self.body.addLayout(self.banners)
        self.device_card = Card()
        self.model = label("", "h1")
        self.sub = label("", "muted")
        self.device_card.add(self.model)
        self.device_card.add(self.sub)
        self.body.addWidget(self.device_card)

        self.attention = Card("Needs attention")
        self.attention_list = QVBoxLayout()
        self.attention.add_layout(self.attention_list)
        self.body.addWidget(self.attention)

        q = Card("Quick controls")
        self.bright = SliderRow(1, 100)
        self.bright.committed.connect(lambda v: self.act("set_brightness", {"percent": v}))
        q.add(Row("Screen brightness", "", self.bright))
        q.add(separator())
        self.profile_name = label("", "")
        self.profile_btn = button("Change", on_click=lambda: self.win.goto("performance"))
        self.profile_row = Row("Performance", "", self.profile_btn)
        q.add(self.profile_row)
        self.body.addWidget(q)

        self.simple_temp = self.simple(Card("Temperature"))
        self.simple_temp_text = label("")
        self.simple_temp.add(self.simple_temp_text)
        self.body.addWidget(self.simple_temp)

        self.therm_card = self.adv(Card("Temperature and fan"))
        self.therm = ThermalPanel(self.win, compact=True)
        self.therm_card.add(self.therm)
        self.therm_card.add(button("Details", on_click=lambda: self.win.goto("performance")))
        self.body.addWidget(self.therm_card)

        self.clocks_card = self.adv(Card("Clock speeds"))
        self.clocks = ClocksPanel(self.win, compact=True)
        self.clocks_card.add(self.clocks)
        self.body.addWidget(self.clocks_card)

        self.bat_card = Card("Battery")
        self.bat_text = label("")
        self.bat_card.add(self.bat_text)
        self.body.addWidget(self.bat_card)

        self._fixes_counts = None
        self._updates = None

    def on_show(self):
        self.b.call("get_fixes", ok=self._got_fixes, err=lambda m: None)

    def _got_fixes(self, fx):
        self._fixes_counts = [f for f in fx if f["level"] == "recommended" and f["status"] == "available"]
        self._render_attention()

    def update_state(self, st):
        d = st["device"]
        self.model.setText(d["model"] or "Unknown device")
        distro = self.win.distro_name
        self.sub.setText(" · ".join(x for x in (distro, f"kernel {d['kernel']}") if x))
        disp = st["display"]["screen"]
        self.bright.setEnabled(bool(disp) and not self.win.brightness_system)
        if disp:
            self.bright.set_value(disp["percent"])
        self.therm.update_state(st["thermal"])
        self.clocks.update_state(st.get("clocks") or {})
        self.simple_temp_text.setText(_simple_thermal_line(st["thermal"]))
        perf = st["performance"]
        if perf.get("available"):
            cur = next((c["label"] for c in perf["choices"] if c["id"] == perf["current"]), perf["current"])
            ov = (st.get("overrides") or {}).get("profile", False)
            cfg = st.get("auto_profile_config")
            names = {c["id"]: c["label"] for c in perf["choices"]}
            self.profile_row.set_desc(
                f"Automatic: {names.get(cfg['battery'], 'System')} on battery, {names.get(cfg['ac'], 'System')} plugged in"
                if cfg and (st.get("overrides") or {}).get("auto_profile") else cur if ov else f"System ({cur})")
        else:
            self.profile_row.set_desc("Switched off by a file on this computer: see Updates & Fixes"
                                      if perf.get("blocked_by") else "Not available on this kernel")
        bat = st["battery"]
        self.bat_card.setVisible(bat.get("present", False))
        if bat.get("present"):
            parts = [f"{bat['percent']}% · {bat['status']}"]
            if bat.get("health_percent"):
                parts.append(f"Capacity is {bat['health_percent']}% of new")
            if bat.get("cycles"):
                parts.append(f"{bat['cycles']} charge cycles")
            parts += _battery_lines(bat)
            self.bat_text.setText("\n".join(parts))
        # banners: only rebuilt when the list changes. Rebuilding them every poll swallowed clicks that landed
        # on a button just as it was replaced.
        banners = []
        if not d["is_surface"]:
            banners.append(("This does not look like a Surface device. Controls that need Surface "
                            "hardware will be missing.", "warn", ""))
        if not self.win.backend.has_daemon:
            banners.append(("The background service isn't running, so this window is read-only.", "warn", "service"))
        kernel = self.win.component("kernel")
        if kernel and kernel.get("installed") and not d["surface_kernel"]:
            banners.append((
                "The linux-surface kernel is installed but you're running a different kernel. Pick the surface "
                "kernel in your boot menu (or set it as default) after a restart.", "warn", ""))
        if banners != getattr(self, "_banner_sig", None):
            self._banner_sig = banners
            while self.banners.count():
                w = self.banners.takeAt(0).widget()
                if w:
                    w.setParent(None)
                    w.deleteLater()
            for text, tone, action in banners:
                extra = [button("Start it", "primary", on_click=self._start_service)] if action == "service" else None
                self.banners.addWidget(Banner(text, tone, extra))
        self._render_attention()

    def _start_service(self):
        self.win.backend.restart_service(
            ok=lambda _: self.win.refresh(),
            err=lambda m: self.win.toast(f"Could not start the service: {m}. Installing the app again usually repairs it."))

    def _render_attention(self):
        items = []
        off = getattr(self.win, "inputs_off", None)
        if off:
            items.append((f"KDE has switched off your Surface's {inputswitch.what(off)}. It isn't broken.", "inputs"))
        if self._fixes_counts:
            items.append((f"{len(self._fixes_counts)} recommended fix{'es' if len(self._fixes_counts) != 1 else ''} "
                          "for your model", "fixes"))
        sw = self.win.software
        if sw and not sw["system"]["repo"] and any(c["installed"] for c in sw["components"]) \
                and sw["assessment"]["level"] != "blocked" and sw["distro"]["family"] in ("debian", "fedora", "arch"):
            items.append(("The Surface update repository isn't set up, so new kernels and drivers won't be found",
                          "software"))
        if self.win.updates:
            items.append((f"{len(self.win.updates)} Surface update{'s' if len(self.win.updates) != 1 else ''} "
                          "available", "software"))
        if items == getattr(self, "_attention_sig", None):
            return
        self._attention_sig = items
        while self.attention_list.count():
            w = self.attention_list.takeAt(0).widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        if not items:
            self.attention_list.addWidget(label("Everything looks good.", "muted"))
        for text, page in items:
            r = QHBoxLayout()
            w = QWidget()
            w.setLayout(r)
            r.setContentsMargins(0, 0, 0, 0)
            r.addWidget(label(text), 1)
            if page == "inputs":
                r.addWidget(button("Turn it on", "primary", self.win.turn_inputs_on))
            else:
                r.addWidget(button("Review", on_click=lambda p=page: self.win.goto(p)))
            self.attention_list.addWidget(w)


# ------------------------------------------------------------------------------------------ memory

class MemoryPage(Page):
    key, title = "memory", "Memory"
    subtitle = "What is using it, and keeping room free on computers with little of it."

    def build(self):
        use = Card("In use now")
        self.use_text = label("Looking…")
        self.use_bar = QProgressBar()
        self.use_bar.setTextVisible(False)
        self.use_bar.setMaximumHeight(8)
        self.zram_text = label("", "muted")
        self.zram_btn = button("Set up compressed memory", "primary", lambda: self._fix("zram-swap"))
        self.zram_btn.hide()
        for w in (self.use_text, self.use_bar, self.zram_text, self.zram_btn):
            use.add(w)
        self.body.addWidget(use)

        keep = Card("Keep memory free")
        self.keep = Toggle()
        self.keep.clicked.connect(self._keep_clicked)
        keep.add(Row("Make room when it runs low",
                     "Compresses part of the memory of apps that have been idle, so the one you're using keeps its own. "
                     "Nothing is closed; an app you come back to may take a moment.", self.keep))
        self.now_btn = button("Compress idle apps now", on_click=self._compress)
        keep.add(self.now_btn)
        self.keep_text = label("", "muted")
        keep.add(self.keep_text)
        self.body.addWidget(keep)

        top = Card("Using the most")
        self.app_rows = []
        for _ in range(6):
            row = QWidget()
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 0, 0, 0)
            name, detail = label("", wrap=False), label("", "muted", wrap=False)
            lay.addWidget(name)
            lay.addStretch(1)
            lay.addWidget(detail)
            row.hide()
            top.add(row)
            self.app_rows.append((row, name, detail))
        self.body.addWidget(top)

        full = Card("If memory does run out")
        self.guard_text = label("")
        self.guard_btn = button("Turn on protection", on_click=lambda: self._fix("oom-guard"))
        self.guard_btn.hide()
        full.add(self.guard_text)
        full.add(self.guard_btn)
        self.body.addWidget(full)
        self.timer = QTimer(self, interval=3000)
        self.timer.timeout.connect(self._poll)

    def on_show(self):
        self._poll()
        self.timer.start()

    def _poll(self):
        if self.win.stack.currentWidget() is not self:
            self.timer.stop()
            return
        if self.isVisible():                        # not while the window is away in the tray
            self.b.call("get_ram", ok=self._got, err=lambda m: None)

    def _got(self, s: dict):
        total, free = s["total"], s["available"]
        slowed = " Programs are waiting for memory right now." if (s["pressure"] or 0) >= 10 else ""
        self.use_text.setText(f"{ram.size(total - free)} of {ram.size(total)} in use, {ram.size(free)} free for "
                              f"programs.{slowed}")
        self.use_bar.setValue(round((total - free) * 100 / total) if total else 0)
        z = s["zram"]
        self.zram_btn.setVisible(not z)
        if not z:
            self.zram_text.setText("Compressed memory isn't set up. On a computer with little memory it is the biggest "
                                   "single help.")
        elif z["stored"] > ram.MiB:
            self.zram_text.setText(f"Compressed memory is holding {ram.size(z['stored'])} in {ram.size(z['takes'])}.")
        else:
            self.zram_text.setText("Compressed memory is set up and not needed yet.")
        ready = bool(s["can"] and z)
        self.keep.setChecked(bool(s["on"]))
        self.keep.setEnabled(ready)
        self.now_btn.setEnabled(ready)
        last = s["last"]
        if not s["can"]:
            text = "This needs Linux 5.19 or newer."
        elif not z:
            text = "Needs compressed memory first."
        elif last:
            text = (f"Last compressed at {time.strftime('%H:%M', time.localtime(last['when']))}: "
                    f"{ram.size(last['moved'])} from {', '.join(last['apps'])}.")
        else:
            text = "Acts when less than a quarter of the memory is free."
        self.keep_text.setText(text)
        for i, (row, name, detail) in enumerate(self.app_rows):
            a = s["apps"][i] if i < len(s["apps"]) else None
            row.setVisible(bool(a))
            if a:
                bits = [ram.size(a["memory"])]
                if a["compressed"] > ram.MiB:
                    bits.append(f"{ram.size(a['compressed'])} more compressed")
                if a["idle"] is not None and a["idle"] >= 60:
                    bits.append(f"idle {a['idle'] // 60} min")
                name.setText(a["name"])
                detail.setText(" · ".join(bits))
        guard = s["guard"]
        self.guard_btn.setVisible(not guard)
        self.guard_text.setText(f"Protected: {guard} closes the biggest program before the computer would freeze."
                                if guard else "Not protected: if memory fills up completely the computer can freeze. "
                                              "Protection closes the biggest program first.")

    def _keep_clicked(self, on):
        self.b.call("set_ram_manager", {"on": on}, ok=lambda _: self._poll(),
                    err=lambda m: (self.win.toast(m), self._poll()))

    def _compress(self):
        self.win.run_job("Compressing idle apps", "compress_ram", {}, lambda ok, msg: self._poll())

    def _fix(self, fix_id: str):
        fix = fixes_mod.get(fix_id)
        if confirm(self, fix.title, fix.summary,
                   "This changes system files. You'll be asked for your password. You can undo it on the Fixes page.",
                   "Apply"):
            self.win.run_job(fix.title, "apply_fix", {"id": fix_id}, lambda ok, msg: self._poll())


# ------------------------------------------------------------------------------------------ display

class DisplayPage(Page):
    key, title = "display", "Display & Keyboard"
    subtitle = "Brightness for the screen and the keyboard backlight."
    TIMEOUTS = [("system", "System (never)"), (5, "5 seconds"), (10, "10 seconds"), (15, "15 seconds"),
                (30, "30 seconds"), (60, "1 minute"), (120, "2 minutes"), (300, "5 minutes")]

    def build(self):
        c = Card()
        self.bright_system = Toggle()
        self.bright_system.clicked.connect(lambda on: self.win.set_brightness_system(on))
        c.add(Row("Let the system control brightness",
                  "On: this app never changes the screen brightness; your desktop and the firmware do. "
                  "Off: use the slider below.", self.bright_system))
        c.add(separator())
        self.bright = SliderRow(1, 100)
        self.bright.committed.connect(lambda v: self.act("set_brightness", {"percent": v}))
        self.bright_row = Row("Screen brightness", "", self.bright)
        c.add(self.bright_row)
        self.body.addWidget(c)
        self.kbd_card = Card()
        self.kbd = SliderRow(0, 3, "")
        self.kbd.committed.connect(lambda v: self.act("set_keyboard", {"level": v}))
        self.kbd_card.add(Row("Keyboard backlight", "Off to brightest.", self.kbd))
        self.kbd_card.add(separator())
        self.kbd_timeout = QComboBox()
        for val, text in self.TIMEOUTS:
            self.kbd_timeout.addItem(text, val)
        self.kbd_timeout.activated.connect(lambda i: self.act("set_kbd_timeout", {"seconds": self.kbd_timeout.itemData(i)}))
        self.kbd_card.add(Row("Turn off after no activity",
                              "System: the app doesn't touch it. When set, the background service notes when any key, "
                              "touch or mouse event happens so it knows you're away. It does not record what you type.",
                              self.kbd_timeout))
        self.body.addWidget(self.kbd_card)
        self.no_kbd = label("This model has no keyboard backlight that Linux can control.", "muted")
        self.body.addWidget(self.no_kbd)

    def update_state(self, st):
        s, k = st["display"]["screen"], st["display"]["keyboard"]
        system = self.win.brightness_system
        self.bright_system.set_silently(system)
        self.bright_row.setEnabled(bool(s) and not system)
        if s:
            self.bright.set_value(s["percent"])
            self.bright_row.set_desc("Controlled by the system." if system else "")
        else:
            self.bright_row.set_desc("No controllable backlight found.")
        self.kbd_card.setVisible(bool(k))
        self.no_kbd.setVisible(not k)
        if k:
            self.kbd.slider.setRange(0, k["max"])
            self.kbd.set_value(k["value"])
            secs = (st.get("overrides") or {}).get("kbd_timeout") or "system"
            i = self.kbd_timeout.findData(secs)
            if i < 0:
                self.kbd_timeout.addItem(f"{secs} seconds", secs)
                i = self.kbd_timeout.count() - 1
            self.kbd_timeout.blockSignals(True)
            self.kbd_timeout.setCurrentIndex(i)
            self.kbd_timeout.blockSignals(False)


# ------------------------------------------------------------------------------------------ performance

class PerformancePage(Page):
    key, title = "performance", "Performance & Thermals"
    subtitle = "Choose how hard the device works. This is the same setting as the Surface power slider on Windows."

    def build(self):
        self.modes_card = Card("Power mode",
                               "The same three choices as Settings, System, Power on Windows, one for when the charger is "
                               "plugged in and one for when it is not. Each sets the Surface performance profile, how much "
                               "the CPU favours speed over saving power, and the CPU's thermal limits (never raised past "
                               "the firmware's own).")
        self.mode_ac, self.mode_batt = QComboBox(), QComboBox()
        for cb, name in ((self.mode_ac, "Plugged in"), (self.mode_batt, "On battery")):
            self.modes_card.add(Row(name, "", cb))
            cb.activated.connect(lambda _i: self._modes_changed())
        self.mode_hint = label("", "muted")
        self.modes_card.add(self.mode_hint)
        self.body.addWidget(self.modes_card)
        self.profiles = ChoiceGroup()
        self.profiles.chosen.connect(self._chosen)
        self.unavailable = label("This kernel doesn't expose a performance profile. The linux-surface kernel does.",
                                 "muted")
        self.body.addWidget(self.profiles)
        self.ac_note = label("Changing the dGPU performance mode only takes effect on AC power.", "muted")
        self.ac_note.hide()
        self.body.addWidget(self.ac_note)
        self.auto_card = Card("Automatic: one profile per power source")
        self.auto_batt, self.auto_ac = QComboBox(), QComboBox()
        for cb, key in ((self.auto_batt, "battery"), (self.auto_ac, "ac")):
            cb.activated.connect(lambda _i: self._auto_changed())
        self.auto_card.add(Row("On battery", "", self.auto_batt))
        self.auto_card.add(Row("Plugged in", "", self.auto_ac))
        self.auto_card.add(label("“System” leaves the profile alone for that power source.", "muted"))
        self.auto_card.hide()
        self.body.addWidget(self.auto_card)
        self.body.addWidget(self.unavailable)
        self.limits_card = Card("Watt and temperature limits")
        self.limits_card.add(label("How many watts the CPU may use and how hot it may run, set separately for the charger, "
                                   "the battery and, on a computer that can tell, tablet mode. Lower is cooler, quieter "
                                   "and longer on battery. The throttle temperature never goes above what the firmware "
                                   "set; the watts and the boost time (how long it may run above the sustained limit) "
                                   "can, only if you allow it below.", "muted"))
        self.lim_source = QComboBox()
        self.lim_source.addItem("Plugged in", "ac")
        self.lim_source.addItem("On battery", "battery")
        self.lim_source.activated.connect(lambda _i: self._show_limits())
        self.limits_card.add(Row("Settings for", "", self.lim_source))
        self.lim_preset = QComboBox()
        for key, name in throttle.PRESETS.items():
            self.lim_preset.addItem(name, key)
        self.lim_preset.activated.connect(self._preset_chosen)
        self.limits_card.add(Row("Preset", "", self.lim_preset))
        self.lim_sliders = {}
        for key, title, lo, suffix in (("temp", "Throttle at", 60, " °C"), ("pl1", "Sustained power", 5, " W"),
                                       ("pl2", "Burst power", 5, " W"), ("window", "Boost time", 1, " s")):
            sl = self.lim_sliders[key] = SliderRow(lo, 100, suffix)
            sl.committed.connect(lambda _v: self._custom_changed())
            self.limits_card.add(Row(title, "", sl))
        self.lim_turbo = Toggle()
        self.lim_turbo.clicked.connect(lambda _on: self._custom_changed())
        self.limits_card.add(Row("Turbo boost", "", self.lim_turbo))
        self.lim_raise = Toggle()
        self.lim_raise.clicked.connect(self._raise_clicked)
        self.limits_card.add(Row("Allow power above the firmware's", "More speed under load, more heat and battery use. "
                                 "Stops at a fixed ceiling; the throttle temperature is not raised.", self.lim_raise))
        self.lim_now = label("", "muted")
        self.limits_card.add(self.lim_now)
        self.limits_card.hide()
        self.body.addWidget(self.limits_card)
        self._limits = None
        self.simple_temp = self.simple(Card("Temperature"))
        self.simple_temp_text = label("")
        self.simple_temp.add(self.simple_temp_text)
        self.body.addWidget(self.simple_temp)
        self.therm_card = self.adv(Card("Temperatures and fan"))
        self.therm = ThermalPanel(self.win)
        self.therm_card.add(self.therm)
        self.body.addWidget(self.therm_card)
        self.clocks_card = self.adv(Card("Clock speeds"))
        self.clocks = ClocksPanel(self.win)
        self.clocks_card.add(self.clocks)
        self.body.addWidget(self.clocks_card)
        self.thermald = self.adv(Card("Thermal daemon"))
        self.thermald_text = label("")
        self.thermald.add(self.thermald_text)
        self.thermald.add(button("See thermal fixes", on_click=lambda: self.win.goto("fixes")))
        self.body.addWidget(self.thermald)

    def _chosen(self, cid: str):
        if cid == "auto":
            ids = [c["id"] for c in (self._perf or {}).get("choices", [])]
            batt = "low-power" if "low-power" in ids else "balanced" if "balanced" in ids else "system"
            ac = "balanced" if "balanced" in ids else "system"
            self.act("set_auto_profile", {"battery": batt, "ac": ac})
        else:
            self.act("set_profile", {"profile": cid})

    def load_limits(self):
        self.b.call("get_throttle", ok=self._got_limits, err=lambda m: None)

    def _got_limits(self, s: dict):
        first = self._limits is None
        self._limits = s
        self.limits_card.setVisible(bool(s.get("supported")))
        if not s.get("supported"):
            return
        if first:
            if s.get("tablet") is not None:
                self.lim_source.addItem("Tablet mode", "tablet")
            self.lim_source.setCurrentIndex(max(0, self.lim_source.findData(s["source"])))
        self._show_limits()

    def _show_limits(self):
        s = self._limits
        if not s or not s.get("supported"):
            return
        src = self.lim_source.currentData()
        setting = s["settings"][src]
        follows = src == "tablet" and setting["preset"] == "default"       # no limits of its own: the power source's
        self.lim_preset.setItemText(self.lim_preset.findData("default"),
                                    "Same as plugged in / on battery" if src == "tablet" else throttle.PRESETS["default"])
        top, v = s["factory"], s["values"][s["power_source"] if follows else src]
        self.lim_preset.setCurrentIndex(max(0, self.lim_preset.findData(setting["preset"])))
        raising = setting["preset"] == "max" or (setting["preset"] == "custom" and bool(setting.get("raise")))
        ceil = s.get("ceiling") or {}
        for key, sl in self.lim_sliders.items():
            have = top.get(key) is not None
            sl.parentWidget().setVisible(have or key != "window")      # only machines with a boost-time setting show it
            hi = ceil.get(key) if raising and ceil.get(key) else top.get(key)
            sl.setEnabled(have)
            if have:
                sl.slider.blockSignals(True)        # a new range can move the handle: that isn't a choice
                sl.slider.setRange(min({"temp": 60, "window": 1}.get(key, 5), hi), hi)
                sl.slider.blockSignals(False)
                sl.set_value(v[key])
        self.lim_raise.setChecked(raising)
        self.lim_raise.setEnabled(setting["preset"] != "max" and bool(ceil.get("pl1")))
        self.lim_turbo.setEnabled(bool(top["turbo"]))
        self.lim_turbo.setChecked(bool(v["turbo"]))
        now = s["now"]
        parts = [f"throttles at {now['temp']} °C" if now["temp"] else "",
                 f"{now['pl1']} W sustained" if now["pl1"] else "", f"{now['pl2']} W burst" if now["pl2"] else "",
                 f"boost for up to {now['window']} s" if now.get("window") else ""]
        self.lim_now.setText("In effect now: " + ", ".join(p for p in parts if p) + ".")

    def _set_limits(self, setting: dict):
        self.b.call("set_throttle", {"source": self.lim_source.currentData(), "setting": setting},
                    ok=lambda _: self.load_limits(), err=lambda m: (self.win.toast(m), self.load_limits()))

    RAISE_WARNING = ("This lets the CPU use more power than the firmware allows, up to {pl1} W sustained and {pl2} W "
                     "burst. It makes the CPU run hotter and use more battery while it works hard, and on a Surface "
                     "Book the CPU and the NVIDIA GPU share cooling. The throttle temperature stays where the firmware "
                     "set it, so the CPU still protects itself. You can switch it off here at any time.")

    def _confirm_raise(self) -> bool:
        c = (self._limits or {}).get("ceiling") or {}
        return confirm(self, "Allow more power than the firmware?", self.RAISE_WARNING.format(pl1=c.get("pl1"), pl2=c.get("pl2")),
                       "", "Allow")

    def _preset_chosen(self, _i):
        key = self.lim_preset.currentData()
        if key == "max" and not self._confirm_raise():
            self._show_limits()                     # put the box back on what is really set
        elif key == "custom":
            self._custom_changed()
        else:
            self._set_limits({"preset": key})

    def _raise_clicked(self, on):
        if on and not self._confirm_raise():
            self._show_limits()
            return
        self._custom_changed()

    def _custom_changed(self):
        setting = {"preset": "custom", "turbo": self.lim_turbo.isChecked(), "raise": self.lim_raise.isChecked()}
        setting.update({k: sl.slider.value() for k, sl in self.lim_sliders.items() if sl.isEnabled()})
        self._set_limits(setting)

    def on_show(self):
        self.load_limits()

    def _modes_changed(self):
        self.act("set_power_modes", {"ac": self.mode_ac.currentData(), "battery": self.mode_batt.currentData()})

    def _show_modes(self, st: dict):
        ok = bool((st.get("performance") or {}).get("available"))
        self.modes_card.setVisible(ok)
        if not ok:
            return
        opts = [("system", "System")] + [(o["id"], o["label"]) for o in st.get("power_mode_options") or []]
        cur = st.get("power_modes") or {}
        for cb, key in ((self.mode_ac, "ac"), (self.mode_batt, "battery")):
            if [cb.itemData(i) for i in range(cb.count())] != [o[0] for o in opts]:
                cb.clear()
                for oid, text in opts:
                    cb.addItem(text, oid)
            if not cb.view().isVisible():
                cb.blockSignals(True)
                cb.setCurrentIndex(max(0, cb.findData(cur.get(key, "system"))))
                cb.blockSignals(False)
        hints = {o["id"]: o["hint"] for o in st.get("power_mode_options") or []}
        self.mode_hint.setText(" ".join(hints[m] for m in dict.fromkeys(m for m in (cur.get("ac"), cur.get("battery")) if m in hints))
                               or "System: the app leaves the power mode to your desktop and the firmware.")

    def _auto_changed(self):
        self.act("set_auto_profile", {"battery": self.auto_batt.currentData(), "ac": self.auto_ac.currentData()})

    def update_state(self, st):
        self._perf = st["performance"]
        self._show_modes(st)
        perf, th = st["performance"], st["thermal"]
        ok = perf.get("available")
        self.profiles.setVisible(bool(ok))
        self.unavailable.setVisible(not ok)
        if not ok and perf.get("blocked_by"):
            self.unavailable.setText(f"Performance modes are switched off by a file on this computer: "
                                     f"{perf['blocked_by']} blocks the driver. Delete that file and restart to get "
                                     "them back. A mode you chose earlier is kept and applied then.")
        self.ac_note.setVisible(bool(ok) and (st.get("device") or {}).get("family") == "book" and st.get("on_ac") is False)
        if ok:
            ovs = st.get("overrides") or {}
            ov, auto = ovs.get("profile", False), ovs.get("auto_profile", False)
            cur_label = next((c["label"] for c in perf["choices"] if c["id"] == perf["current"]), perf["current"])
            self.profiles.set_choices([{"id": "system", "label": "System",
                                        "hint": "Let your system decide (desktop power settings, firmware)."},
                                       {"id": "auto", "label": "Automatic",
                                        "hint": "A different profile on battery and when plugged in."}]
                                      + perf["choices"])
            self.profiles.set_hint("system", f"Let your system decide (desktop power settings, firmware). "
                                              f"Right now: {cur_label}.")
            self.profiles.set_current("auto" if auto else perf["current"] if ov else "system")
            cfg = st.get("auto_profile_config")
            self.auto_card.setVisible(bool(auto and cfg))
            if auto and cfg:
                opts = [("system", "System")] + [(c["id"], c["label"]) for c in perf["choices"]]
                for cb, key in ((self.auto_batt, "battery"), (self.auto_ac, "ac")):
                    if [cb.itemData(i) for i in range(cb.count())] != [o[0] for o in opts]:
                        cb.clear()
                        for oid, text in opts:
                            cb.addItem(text, oid)
                    if not cb.view().isVisible():
                        cb.blockSignals(True)
                        cb.setCurrentIndex(max(0, cb.findData(cfg[key])))
                        cb.blockSignals(False)
        self.therm.update_state(th)
        self.clocks.update_state(st.get("clocks") or {})
        self.simple_temp_text.setText(_simple_thermal_line(th))
        td = th["thermald"]
        self.thermald_text.setText(
            "thermald is running." if td["active"] else
            "thermald is installed but not running." if td["installed"] else
            "thermald is not installed. It lets the CPU throttle gently before the hardware throttles hard.")


# ------------------------------------------------------------------------------------------ power & sleep

LID = [("suspend", "Sleep"), ("ignore", "Do nothing"), ("lock", "Lock the screen"), ("hibernate", "Hibernate"),
       ("poweroff", "Shut down")]
SLEEP_NAMES = {"s2idle": "Modern standby (recommended)", "deep": "Deep sleep (S3)", "shallow": "Shallow",
               "platform": "Platform"}


class PowerPage(Page):
    key, title = "sleep", "Power & Sleep"
    subtitle = "Sleep, wake and battery."

    def build(self):
        c = Card("Sleep")
        self.sleep_system = Toggle()
        self.sleep_system.clicked.connect(self._sleep_master)
        c.add(Row("Let the system manage sleep",
                  "On: this app doesn't change the sleep mode, lid behaviour or lid wake, and gives back anything it "
                  "changed. Off: choose them below.", self.sleep_system))
        c.add(separator())
        self.mode = QComboBox()
        self.mode.activated.connect(lambda i: self.act("set_mem_sleep", {"mem_sleep": self.mode.itemData(i)}))
        self.mode_row = Row("Sleep mode", "", self.mode)
        c.add(self.adv(self.mode_row))
        c.add(self.adv(separator()))
        self.lid = QComboBox()
        self.lid.addItem("System", "default")
        for k, v in LID:
            self.lid.addItem(v, k)
        self.lid.activated.connect(lambda i: self.act("set_lid_action", {"action": self.lid.itemData(i)}))
        self.lid_row = Row("When the lid closes", "Applies on battery and on power.", self.lid)
        c.add(self.lid_row)
        c.add(separator())
        self.lidwake = Toggle()
        self.lidwake.clicked.connect(lambda on: self.act("set_lid_wake", {"enabled": on}))
        self.lidwake_row = Row("Wake when the lid opens", "", self.lidwake)
        c.add(self.lidwake_row)
        c.add(separator())
        self.s0ix = label("", "muted")
        c.add(self.adv(self.s0ix))
        row = QHBoxLayout()
        row.addWidget(button("Sleep now", on_click=lambda: self.act("sleep_now", {"kind": "suspend"})))
        self.hib = button("Hibernate", on_click=lambda: self.act("sleep_now", {"kind": "hibernate"}))
        row.addWidget(self.hib)
        row.addStretch(1)
        c.add_layout(row)
        self.body.addWidget(c)

        self.bat = Card("Battery")
        self.bat_text = label("")
        self.bat.add(self.bat_text)
        self.limit_on = Toggle()
        self.limit_on.clicked.connect(self._limit_toggled)
        self.limit_toggle_row = Row("Limit charging", "Off: the system decides (charges to 100%). On: stop at the level "
                                                      "below, which makes the battery last longer.", self.limit_on)
        self.bat.add(self.limit_toggle_row)
        self.limit = SliderRow(50, 100)
        self.limit.committed.connect(lambda v: self.act("set_charge_limit", {"charge_limit": v}))
        self.limit_row = Row("Charge limit", "", self.limit)
        self.bat.add(self.limit_row)
        # Where the kernel offers no charge limit, a reminder is the honest alternative
        self.no_limit = label("This device's battery driver doesn't offer a charge limit to Linux, so nothing here can "
                              "stop charging. The app can remind you to unplug instead.", "muted")
        self.bat.add(self.no_limit)
        self.remind_on = Toggle()
        self.remind_on.clicked.connect(lambda on: prefs.put("reminder_on", on))
        self.remind_toggle_row = Row("Remind me to unplug", "A notification when charging reaches the level below. "
                                                            "Needs the app running (it stays in the tray).", self.remind_on)
        self.bat.add(self.remind_toggle_row)
        self.remind = SliderRow(50, 100)
        self.remind.set_value(int(prefs.get("reminder_pct", 80)))
        self.remind.committed.connect(lambda v: prefs.put("reminder_pct", v))
        self.remind_row = Row("Remind at", "", self.remind)
        self.bat.add(self.remind_row)
        self.body.addWidget(self.bat)

    def _sleep_master(self, on: bool):
        prefs.put("sleep_manual", not on)
        if on:
            self.act("sleep_system")
        else:
            self.win.refresh()

    def _limit_toggled(self, on: bool):
        if on:
            self.act("set_charge_limit", {"charge_limit": 80})
        else:
            self.act("set_charge_limit", {"charge_limit": "system"})

    def update_state(self, st):
        sl = st["sleep"]
        modes = sl["mem_sleep"]["modes"]
        ov = (st.get("overrides") or {})
        self.mode.blockSignals(True)
        want = ["system"] + modes
        if [self.mode.itemData(i) for i in range(self.mode.count())] != want:
            self.mode.clear()
            self.mode.addItem("System", "system")
            for m in modes:
                self.mode.addItem(SLEEP_NAMES.get(m, m), m)
        cur = sl["mem_sleep"]["current"]
        self.mode.setCurrentIndex(self.mode.findData(cur) if ov.get("mem_sleep") and cur in modes else 0)
        self.mode.blockSignals(False)
        manual = prefs.get("sleep_manual", None)
        if manual is None:       # first time: manual if the app is already overriding anything
            manual = bool(ov.get("mem_sleep") or ov.get("lid_wake") or sl["lid_action"] != "default")
        manual = bool(manual) if not isinstance(manual, str) else manual.lower() == "true"
        self.sleep_system.set_silently(not manual)
        self.lid_row.setEnabled(manual)
        self.mode_row.setEnabled(len(modes) > 1 and manual)
        self.mode_row.set_desc("Only one mode is available on this device." if len(modes) <= 1 else
                               "System leaves it to the kernel. A choice here is re-applied after every wake. Switching "
                               "back to System takes full effect after a restart.")
        i = self.lid.findData(sl["lid_action"])
        if i >= 0 and not self.lid.view().isVisible():
            self.lid.setCurrentIndex(i)
        self.lidwake_row.setEnabled(sl["lid_wake"] is not None and manual)
        if sl["lid_wake"] is not None:
            self.lidwake.set_silently(sl["lid_wake"])
        else:
            self.lidwake_row.set_desc("No lid wake control on this device.")
        r = sl.get("s0ix_residency_us")
        self.s0ix.setText(f"Time spent in low-power idle since boot: {r / 1e6 / 60:.0f} min. If this stays at 0 "
                          "after sleeping, the device isn't reaching its deepest sleep state." if r is not None else
                          "Low-power idle statistics aren't available.")
        self.hib.setEnabled(sl["can_hibernate"])
        b = st["battery"]
        self.bat.setVisible(b.get("present", False))
        if b.get("present"):
            lines = [f"{b['percent']}% · {b['status']}"]
            if b.get("health_percent"):
                lines.append(f"Health: {b['health_percent']}% of original capacity")
            lines += _battery_lines(b)
            self.bat_text.setText("\n".join(lines))
            lim = b.get("charge_limit")
            on = bool((st.get("overrides") or {}).get("charge_limit", False))
            self.limit_toggle_row.setVisible(lim is not None)
            self.limit_row.setVisible(lim is not None and on)
            for w in (self.no_limit, self.remind_toggle_row, self.remind_row):
                w.setVisible(lim is None)
            if lim is not None:
                self.limit_on.set_silently(on)
                self.limit.set_value(lim)
            else:
                self.remind_on.set_silently(bool(prefs.get("reminder_on", False)))


# ------------------------------------------------------------------------------------------ surface book

class BookPage(Page):
    key, title = "book", "Surface Book"
    subtitle = "Detach the screen and manage the discrete GPU."

    def build(self):
        c = Card("Screen")
        self.mode = label("", "big")
        c.add(self.mode)
        self.detail = label("", "muted")
        c.add(self.detail)
        self.detach_btn = button("Detach screen", "primary", self.detach)
        row = QHBoxLayout()
        row.addWidget(self.detach_btn)
        row.addStretch(1)
        c.add_layout(row)
        self.hint = label("Close apps using the keyboard base (and eject USB drives plugged into it) first. "
                          "The screen releases a few seconds after you confirm.", "muted")
        c.add(self.hint)
        self.body.addWidget(c)
        self.dtx_card = Card("Detach daemon")
        self.dtx_pill = Pill("", "muted")
        self.dtx_btn = button("Install", "primary", lambda: self.win.install(["dtx"]))
        holder = QWidget()
        hl = QHBoxLayout(holder)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(self.dtx_pill)
        hl.addWidget(self.dtx_btn)
        self.dtx_row = Row("surface-dtx-daemon", "", holder)
        self.dtx_card.add(self.dtx_row)
        self.dtx_card.hide()
        self.body.addWidget(self.dtx_card)
        self.gpu = Card("Discrete GPU")
        self.gpu_text = label("")
        self.gpu.add(self.gpu_text)
        self.gpu_on = Toggle()
        self.gpu.add(Row("Keep the GPU powered", "Off: the system decides and lets it sleep when idle, which saves battery. "
                         "Turn on if a game or compute job stutters.", self.gpu_on))
        self.gpu_on.clicked.connect(lambda on: self.act("set_dgpu_power", {"dgpu_always_on": on}))
        self.offload = label("Run a program on the NVIDIA GPU (with NVIDIA's driver): start it from a terminal as "
                             "<code>__NV_PRIME_RENDER_OFFLOAD=1 __GLX_VENDOR_LIBRARY_NAME=nvidia &lt;program&gt;</code>. "
                             "For Vulkan games also add <code>__VK_LAYER_NV_optimus=NVIDIA_only</code>. Close it before "
                             "detaching the screen.", "muted")
        self.offload.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.offload.hide()
        self.gpu.add(self.offload)
        self.nv_btn = button("Install NVIDIA driver…", "primary", lambda: self.win.install_nvidia())
        self.nv_row = Row("NVIDIA driver", "", self.nv_btn)
        self.gpu.add(self.nv_row)
        self.body.addWidget(self.gpu)
        self.gpu_missing = Card("NVIDIA GPU not found")
        self.gpu_missing.add(label("No NVIDIA GPU is working while the keyboard base is attached: it is missing from the PCI bus, or it is "
                                   "there with no driver using it (nvidia-smi says \"No devices found\"). This can happen after "
                                   "the screen is detached and put back. The service already looks again a few seconds "
                                   "after the base returns; you can ask it to look now. If your Surface Book has no "
                                   "separate graphics chip, there is nothing to find.", "muted"))
        self.stuck_text = label("")
        self.stuck_text.hide()
        self.gpu_missing.add(self.stuck_text)
        row = QHBoxLayout()
        self.stuck_btn = button("Close those programs…", "primary", self.close_holders)
        self.stuck_btn.hide()
        row.addWidget(self.stuck_btn)
        row.addWidget(button("Look for the GPU again", "primary", self.rescan_gpu))
        row.addStretch(1)
        self.gpu_missing.add_layout(row)
        self.gpu_missing.hide()
        self.body.addWidget(self.gpu_missing)
        self.holders, self.asked_stuck = [], False

    def rescan_gpu(self):
        self.win.run_job("Looking for the NVIDIA GPU", "rescan_dgpu", {}, lambda ok, msg: self._look_again())

    def _look_again(self):
        self.asked_stuck = False          # ask again whether the driver is still waiting
        self.win.refresh()

    def _got_stuck(self, info):
        self.holders = (info or {}).get("holders") or []
        if info:
            names = ", ".join(f"{u['comm']} (pid {u['pid']})" for u in self.holders[:8])
            self.stuck_text.setText("NVIDIA's driver is still waiting for the old GPU to be let go, so it cannot be set "
                                    "up again." + (f" It is open in {names}." if names else " Restart to get it back."))
        self.stuck_text.setVisible(info is not None)
        self.stuck_btn.setVisible(bool(self.holders))

    def close_holders(self):
        names = "\n".join(f"• {u['comm']} (pid {u['pid']})" for u in self.holders[:12])
        if confirm(self, "Close these programs?",
                   "Anything unsaved in them is lost. The desktop itself is never closed.", names, "Close them",
                   danger=True):
            self.win.run_job("Closing programs that hold the NVIDIA GPU", "close_dgpu_holders", {},
                             lambda ok, msg: self._look_again())

    def on_show(self):
        self.b.call("get_slow_state", ok=self._got_slow, err=lambda m: None)

    def _got_slow(self, s):
        d = s.get("dtx")
        self.dtx_card.setVisible(d is not None)
        if d is None:
            return
        if not d["installed"]:
            self.dtx_pill.set("Not installed", "muted")
            self.dtx_btn.setText("Install")
            self.dtx_btn.setVisible(True)
            self.dtx_row.set_desc("Makes detaching fast and safe: it runs your unmount script first and shows a "
                                  "notification when the latch releases.")
        elif d["running"]:
            self.dtx_pill.set("Running", "good")
            self.dtx_btn.setVisible(False)
            self.dtx_row.set_desc("")
        else:
            self.dtx_pill.set("Not running", "warn")
            self.dtx_btn.setText("Enable services")
            self.dtx_btn.setVisible(True)
            st = d["state"]
            bits = [f"{u.removesuffix('.service')}: {v}" for u, v in st["system"].items()]
            bits += [f"{u.removesuffix('.service')} ({user}): {v}" for user, per in st["user"].items() for u, v in per.items()]
            self.dtx_row.set_desc(" · ".join(bits))

    def detach(self):
        # ask the service first which programs have the NVIDIA GPU open; detaching under them can break it
        self.b.call("get_dgpu_users", ok=self._detach_checked, err=lambda m: self._detach_checked([]))

    def _detach_checked(self, users):
        if users:
            names = "\n".join(f"• {u['comm']} (pid {u['pid']})" for u in users[:12]) + ("\n• and more" if len(users) > 12 else "")
            if not confirm(self, "The NVIDIA GPU is in use",
                           "These programs have the NVIDIA GPU open. Close them first. If you detach now, the GPU "
                           "stays missing until you restart, and shutting down may hang.", names, "Detach anyway",
                           danger=True):
                return
        elif not confirm(self, "Detach the screen?", "Save your work and eject anything plugged into the keyboard base.",
                         "The screen unlocks a few seconds after you confirm.", "Detach", danger=True):
            return
        self.act("detach_clipboard", {"force": bool(users)},
                 ok=lambda _: self.win.toast("Request sent. Wait for the latch to release."))

    def update_state(self, st):
        bk = st["book"]
        if bk.get("dtx"):
            names = {"laptop": "Laptop", "tablet": "Tablet", "studio": "Studio"}
            self.mode.setText(names.get(bk.get("mode"), "Unknown"))
            self.detail.setText(f"Latch {bk.get('latch') or 'unknown'}" +
                                (" · the NVIDIA GPU is disconnected so the screen can come off"
                                 if bk.get("released") and bk.get("base_attached") is not False else ""))
            self.detach_btn.setEnabled(bk.get("mode") != "tablet")
        else:
            self.mode.setText("Detach unavailable")
            self.detail.setText("The detach device /dev/surface/dtx was not found. Boot the linux-surface kernel.")
            self.detach_btn.setEnabled(False)
        g = bk.get("dgpu")
        missing = (bool(bk.get("dtx")) and bk.get("base_attached") is not False and not bk.get("released")
                   and (not g or not g.get("driver")))
        self.gpu_missing.setVisible(missing)
        if missing and not self.asked_stuck:
            self.asked_stuck = True
            self.b.call("get_gpu_stuck", ok=self._got_stuck, err=lambda m: None)
        elif not missing:
            self.asked_stuck = False
            self._got_stuck(None)
        self.gpu.setVisible(bool(g))
        if g:
            self.gpu_text.setText(f"{g.get('driver') or 'No driver'} · power state {g.get('power_state') or '?'} "
                                  f"({g.get('runtime_status') or '?'})")
            self.gpu_on.set_silently(g.get("power_control") == "on")
            drv = g.get("driver")
            self.offload.setVisible(drv == "nvidia")
            self.nv_row.setVisible(drv != "nvidia")
            self.nv_row.set_desc("Using the open 'nouveau' driver: fine for the desktop, slow for games and no CUDA. "
                                 "NVIDIA's own driver gives full speed." if drv == "nouveau" else
                                 "No driver is loaded for the GPU yet." if not drv else f"Using the {drv} driver.")


# ------------------------------------------------------------------------------------------ touch & pen

class PenPage(Page):
    key, title = "pen", "Touch & Pen"
    subtitle = "Touchscreen, touchpad and Surface Pen input."

    def build(self):
        self.status = Card("Status")
        self.rows = QVBoxLayout()
        self.status.add_layout(self.rows)
        self.body.addWidget(self.status)
        pad = Card("Touchpad", "A click you can hear that does nothing? The click test shows whether the touchpad sent "
                               "it, and so where it was lost.")
        r = QHBoxLayout()
        self.click_test = button("Touchpad click test\u2026", on_click=self._click_test)
        r.addWidget(self.click_test)
        r.addStretch(1)
        pad.add_layout(r)
        self.body.addWidget(pad)
        self.help = Card("Fix problems")
        self.help.add(label("If touch or the pen stops responding, restarting the touch service usually brings it "
                            "back.", "muted"))
        r = QHBoxLayout()
        self.restart = button("Restart touch service", on_click=lambda: self.act(
            "restart_touch", ok=lambda _: self.win.toast("Touch service restarted")))
        self.install = button("Install touch support", "primary", lambda: self.win.install(["iptsd", "libwacom"]))
        self.install_rot = button("Install rotation support", "primary", lambda: self.win.install(["sensors"]))
        self.install_rot.hide()
        r.addWidget(self.restart)
        r.addWidget(self.install)
        r.addWidget(self.install_rot)
        r.addStretch(1)
        self.help.add_layout(r)
        self.help.add(label("The Surface Pen's back button can be remapped with the community tool "
                            "<a href='https://github.com/qzed/linux-surface-pen-button-remap'>"
                            "linux-surface-pen-button-remap</a>.", "muted")).setOpenExternalLinks(True)
        self.body.addWidget(self.help)

    def _click_test(self):
        from .clicktest import ClickTestDialog
        ClickTestDialog(self, self.b).exec()

    def on_show(self):
        self.b.call("get_slow_state", ok=self._got, err=self.win.toast)

    def _got(self, s):
        p = s["pen"]
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            if w:
                w.deleteLater()

        def add(title, pill):
            self.rows.addWidget(Row(title, "", pill))
        add("Touchscreen / touchpad", Pill(", ".join(p["touch_devices"]) or "Not detected",
                                          "good" if p["touch_devices"] else "muted"))
        add("Surface Pen", Pill(", ".join(p["pen_devices"]) or "Not detected", "good" if p["pen_devices"] else "muted"))
        add("Touch service (iptsd)", Pill("Running" if p["iptsd_active"] else "Installed" if p["iptsd_installed"]
                                          else "Not installed", "good" if p["iptsd_active"] else "warn"))
        add("Screen rotation metadata (libwacom-surface)", Pill("Installed" if p["libwacom_surface"] else "Not installed",
                                                                 "good" if p["libwacom_surface"] else "muted"))
        sn = s.get("sensors") or {}
        if sn.get("accelerometer"):
            add("Accelerometer (screen rotation)", Pill("Found", "good"))
            add("Rotation service (iio-sensor-proxy)", Pill("Installed" if sn["proxy_installed"] else "Not installed",
                                                            "good" if sn["proxy_installed"] else "warn"))
        else:
            add("Accelerometer (screen rotation)", Pill("Not detected", "muted"))
        if sn.get("light"):
            add("Ambient light sensor", Pill("Found", "good"))
        if sn.get("tablet_switch"):
            add("Tablet-mode switch", Pill(sn["tablet_switch"], "good"))
        self.install_rot.setVisible(bool(sn.get("accelerometer")) and not sn.get("proxy_installed"))
        self.restart.setEnabled(bool(p["iptsd_units"]))
        self.install.setVisible(not p["iptsd_installed"])


# ------------------------------------------------------------------------------------------ cameras

WIKI_STATUS = {"ok": ("Works", "good"), "partial": ("Partly works", "warn"), "none": ("Not supported yet", "bad"),
               "unconfirmed": ("Unconfirmed", "warn"), "unknown": ("Unknown", "muted")}


class CameraPage(Page):
    key, title = "camera", "Cameras"
    subtitle = "Camera drivers and the software that goes with them."

    def build(self):
        self.status = Card("This device")
        self.rows = QVBoxLayout()
        self.status.add_layout(self.rows)
        self.body.addWidget(self.status)
        c = Card("Set up")
        c.add(label("Cameras behind Intel's image processor need extra userspace software (libcamera) and "
                    "firmware. Ordinary USB (UVC) webcams work without it.", "muted"))
        r = QHBoxLayout()
        r.addWidget(button("Install camera support", "primary", lambda: self.win.install(["camera"])))
        r.addWidget(button("Check camera fixes", on_click=lambda: self.win.goto("fixes")))
        r.addStretch(1)
        c.add_layout(r)
        self.body.addWidget(c)
        self.vcam_card = Card("Virtual camera")
        self.vcam_on = Toggle()
        self.vcam_on.clicked.connect(lambda on: self.act("set_virtualcam", {"on": on}, ok=lambda _: self.on_show()))
        self.vcam_row = Row("Share the camera as /dev/video42",
                            "Programs that don't know libcamera can then use it as an ordinary webcam. Switch it off when "
                            "you don't need it.", self.vcam_on)
        self.vcam_card.add(self.vcam_row)
        self.vcam_card.hide()
        self.body.addWidget(self.vcam_card)
        self.community_host = self.adv(QWidget())
        self.community_box = QVBoxLayout(self.community_host)
        self.community_box.setContentsMargins(0, 0, 0, 0)
        self.community_box.setSpacing(12)
        self.body.addWidget(self.community_host)

    def on_show(self):
        self.b.call("get_slow_state", ok=self._got, err=self.win.toast)
        self.b.call("get_community", ok=self._got_community, err=lambda m: None)

    # ---- community drivers
    def _got_community(self, drivers):
        while self.community_box.count():
            w = self.community_box.takeAt(0).widget()
            if w:
                w.deleteLater()
        if not drivers:
            return
        hdr = Card("Community drivers")
        hdr.add(label("These are unofficial drivers made by individuals for your exact model. linux-surface has not "
                      "reviewed them. You can install them from here, after a clear warning.", "muted"))
        self.community_box.addWidget(hdr)
        for d in drivers:
            c = Card()
            head = QHBoxLayout()
            head.addWidget(label(d["title"], "h2"), 1)
            head.addWidget(Pill("Installed" if d["installed"] else "Unofficial", "good" if d["installed"] else "bad"))
            c.add_layout(head)
            c.add(label(d["summary"]))
            if d["not_included"]:
                c.add(label(d["not_included"], "muted"))
            c.add(label(f"Licence: {d['license']} · Language: {d['language']} · Pinned to commit {d['commit'][:10]}",
                        "muted"))
            row = QHBoxLayout()
            row.addWidget(button("Install…", "danger", lambda dd=d: self.install_community(dd)))
            if d["installed"]:
                row.addWidget(button("Remove", on_click=lambda dd=d: self.remove_community(dd)))
            lk = QLabel(f"<a href='{d['url']}'>Read the source</a>")
            lk.setOpenExternalLinks(True)
            row.addStretch(1)
            row.addWidget(lk)
            c.add_layout(row)
            self.community_box.addWidget(c)

    def install_community(self, d):
        details = (f"Source: {d['url']}\nPinned commit: {d['commit']}\n"
                   + ("Runs the author's installer in a terminal as you; it will ask for your password there."
                      if d["mode"] == "terminal" else "Builds kernel modules (DKMS) as administrator from that commit."))
        intro = "This is a community project, not part of linux-surface. " + (d["not_included"] or "")
        if not confirm_risk(self, "Unofficial driver. Installing it is at your own risk", intro.strip(), d["risks"],
                            details, "Install anyway"):
            return
        if d["mode"] == "dkms":
            self.win.run_job(d["title"], "install_community", {"id": d["id"], "accept_risk": True},
                             lambda ok, m: self.on_show())
        else:
            self._run_terminal(d, undo=False)

    def remove_community(self, d):
        if not confirm(self, d["title"], "Remove this driver?", "", "Remove"):
            return
        if d["mode"] == "dkms":
            self.win.run_job(d["title"], "remove_community", {"id": d["id"]}, lambda ok, m: self.on_show())
        else:
            self._run_terminal(d, undo=True)

    def _run_terminal(self, d, undo: bool):
        drv = community.by_id(d["id"])
        cache = Path.home() / ".cache" / "surface-companion" / "community"
        self.win.toast("Downloading the pinned version...")

        def launch(src):
            cmd = community.terminal_command(community.script_argv(drv, src, undo))
            if not cmd:
                notify(self, "No terminal found",
                       "Open a terminal and run:\n\n" + " ".join(community.script_argv(drv, src, undo)))
                return
            subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.win.toast("Opened a terminal. Come back here when it says it has finished.")
        self.b.run_local(lambda: community.fetch(drv, cache, lambda _l: None), ok=launch, err=self.win.toast)

    def _got(self, s):
        cam = s["camera"]
        vc = s.get("virtualcam") or {"installed": False}
        self.vcam_card.setVisible(bool(vc["installed"]))
        if vc["installed"]:
            self.vcam_on.set_silently(any(v == "active" for v in vc["active"].values()))
            self.vcam_row.setEnabled(bool(vc["active"]))
            if not vc["active"]:
                self.vcam_row.set_desc("Nobody is logged in to run it for.")
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            if w:
                w.deleteLater()
        txt, tone = WIKI_STATUS.get(cam["wiki_status"], WIKI_STATUS["unknown"])
        self.rows.addWidget(Row("Camera hardware", f"Image processor: {cam['isp']}. Status is what the linux-surface wiki reports "
                                "for this model, not a test of your system."
                                + (f"\n{cam['note']}" if cam.get("note") else ""), Pill("Wiki: " + txt.lower(), tone)))
        if cam.get("ir_supported") is False:
            self.rows.addWidget(Row("IR camera (Windows Hello)", "The linux-surface wiki lists the infrared camera as "
                                    "unsupported on this model.", Pill("Not supported", "bad")))
        nodes = cam["video_nodes"]
        self.rows.addWidget(Row("Camera devices found", ", ".join(f"{n['node']}: {n['name']}" for n in nodes) or "",
                                Pill(f"{len(nodes)}" if nodes else "None", "good" if nodes else "bad")))
        self.rows.addWidget(self.adv(Row("Kernel drivers loaded", ", ".join(cam["modules"]) or "",
                                         Pill("Yes" if cam["modules"] else "None", "good" if cam["modules"] else "muted"))))
        self.rows.addWidget(self.adv(Row("IPU3 firmware", "", Pill("Present" if cam["ipu3_firmware"] else "Missing",
                                                                   "good" if cam["ipu3_firmware"] else "muted"))))
        self.rows.addWidget(Row("libcamera", "", Pill("Installed" if cam["libcamera"] else "Not installed",
                                                      "good" if cam["libcamera"] else "muted")))
        self.rows.addWidget(self.adv(Row("PipeWire camera plugin", "Lets browsers and video-call apps use libcamera cameras.",
                                         Pill("Installed" if cam["pipewire_libcamera"] else "Not installed",
                                              "good" if cam["pipewire_libcamera"] else "muted"))))


# ------------------------------------------------------------------------------------------ fixes

LEVEL = {"recommended": ("Recommended", "link"), "optional": ("Optional", "muted"), "advisory": ("Info", "warn")}


class FixesPage(Page):
    key, title = "fixes", "Fixes"
    subtitle = ("Workarounds the linux-surface project documents for known Surface problems. Only fixes that apply "
                "to your device are shown. Each one can be undone.")

    def build(self):
        self.auto_card = Card("Automatic fixes")
        self.auto_on = Toggle()
        self.auto_on.clicked.connect(self._auto_toggled)
        self.auto_row = Row("Apply fixes automatically",
                            "Keeps the recommended fixes for this model, and any you mark “Keep applied”, in place for "
                            "everyone who uses this computer. Checks after start-up, after every software update and "
                            "once a day, and puts back fixes an update undid. Never restarts the computer. Undoing a "
                            "fix stops it being applied again.", self.auto_on)
        self.auto_card.add(self.auto_row)
        self.auto_restart = label("", "warn")
        self.auto_restart.hide()
        self.auto_card.add(self.auto_restart)
        self.auto_held = QVBoxLayout()
        self.auto_card.add_layout(self.auto_held)
        self.auto_hist = self.adv(label("", "muted"))
        self.auto_card.add(self.auto_hist)
        self.auto_now = self.adv(button("Check now", on_click=self._auto_now))
        self.auto_card.add(self.auto_now)
        self.body.addWidget(self.auto_card)
        self._auto = {}
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search fixes")
        self.search.setAccessibleName("Search fixes")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _: self.render(self._fixes))
        self.view_filter = QComboBox()
        self.view_filter.setAccessibleName("Which fixes to show")
        for key, name in self.FILTERS:
            self.view_filter.addItem(name, key)
        self.view_filter.activated.connect(lambda _: self.render(self._fixes))
        bar.addWidget(self.search, 1)
        bar.addWidget(self.view_filter)
        self.body.addLayout(bar)
        self.summary = label("", "muted")
        self.body.addWidget(self.summary)
        self._open_cats: set[str] = set()
        self._closed_cats: set[str] = set()
        self.fix_widgets: dict[str, QWidget] = {}
        self.list = QVBoxLayout()
        self.list.setSpacing(12)
        self.body.addLayout(self.list)
        self.empty = label("No known fixes apply to this device.", "muted")
        self.body.addWidget(self.empty)
        self.hidden_note = label("", "muted")
        self.hidden_note.hide()
        self.body.addWidget(self.hidden_note)
        self._fixes = []
        self._choice_boxes: dict[str, QComboBox] = {}

    def on_show(self):
        self.b.call("get_autofix", ok=self._got_auto, err=lambda m: None)
        self.b.call("get_fixes", ok=self.render, err=self.win.toast)

    def mode_changed(self):
        self.render(self._fixes)

    # -- automatic fixes
    def _got_auto(self, a: dict):
        self._auto = a or {}
        self.auto_on.setChecked(bool(self._auto.get("enabled", True)))
        titles = {f["id"]: f["title"] for f in self._fixes}
        pend = self._auto.get("restart") or []
        self.auto_restart.setVisible(bool(pend))
        self.auto_restart.setText("Restart to finish: " + ", ".join(titles.get(i, i) for i in pend) + ".")
        while self.auto_held.count():
            it = self.auto_held.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()
        for fid in self._auto.get("held") or []:
            last = next((e for e in reversed(self._auto.get("history") or []) if e["id"] == fid), {})
            w = Row(f"Not applied: {titles.get(fid, fid)}",
                    "Failed twice, so it is no longer tried automatically. " + (last.get("msg") or ""),
                    button("Try again", on_click=lambda _=False, i=fid: self._retry(i)))
            self.auto_held.addWidget(w)
        hist = (self._auto.get("history") or [])[-5:]
        words = {"applied": "Applied", "repaired": "Put back", "failed": "Failed", "held": "Stopped trying", "waiting": "Waiting for you"}
        self.auto_hist.setText("Recent: " + "; ".join(
            f"{time.strftime('%d %b %H:%M', time.localtime(e['t']))} {words.get(e['event'], e['event'])} "
            f"{e['title']}" for e in reversed(hist)) if hist else "Nothing applied automatically yet.")
        if self._fixes:
            self.render(self._fixes)

    def _auto_toggled(self):
        on = self.auto_on.isChecked()
        self.b.call("set_autofix", {"enabled": on}, ok=lambda _: self.on_show(),
                    err=lambda m: (self.auto_on.setChecked(not on), self.win.toast(m)))

    def _auto_now(self):
        self.win.run_job("Checking fixes", "run_autofix", {}, lambda ok, msg: self.on_show())

    def _retry(self, fid):
        self.b.call("retry_fix", {"id": fid}, ok=lambda _: self._auto_now(), err=self.win.toast)

    def _keep(self, f, on: bool):
        self.b.call("set_fix_keep", {"id": f["id"], "keep": on}, ok=lambda _: self.on_show(), err=self.win.toast)

    # Fixes are grouped by what they are about. A section opens by itself when something in it needs attention.
    CATEGORY_ORDER = ("Boot", "Power", "Performance", "Thermals", "Sleep", "Graphics", "Surface Book", "Input", "Touch",
                      "Audio", "Camera", "Wi-Fi", "Network", "Memory", "Packages")
    FILTERS = (("all", "Everything"), ("attention", "Needs attention"), ("applied", "In place"),
               ("optional", "Optional"), ("info", "Information only"))

    @staticmethod
    def bucket(f: dict) -> str:
        """attention | applied | info | optional: what the person should make of this fix."""
        if f.get("failed") or f["status"] == "conflict":
            return "attention"
        if f["status"] == "applied":
            return "applied"
        if f["level"] == "advisory" or not f["applicable"] or f["status"] == "not-needed":
            return "info"
        return "attention" if f["level"] == "recommended" else "optional"

    def _toggled(self, cat: str, opened: bool):
        (self._open_cats.add if opened else self._open_cats.discard)(cat)
        (self._closed_cats.discard if opened else self._closed_cats.add)(cat)

    def render(self, fx):
        self._fixes = fx
        self._choice_boxes = {}
        self.fix_widgets = {}
        while self.list.count():
            w = self.list.takeAt(0).widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        hidden = 0
        if not self.win.advanced:
            shown = [f for f in fx if f["level"] == "recommended" and f["status"] != "not-needed"
                     or f["status"] == "applied" or f.get("failed")
                     # the Home page sends people here for this one, so Simple view has to show it
                     or (f["id"] == "platform-profile-driver" and f["status"] == "available")]
            hidden = len(fx) - len(shown)
            fx = shown
        self.hidden_note.setVisible(bool(hidden))
        self.hidden_note.setText(f"{hidden} more optional or informational fix{'es' if hidden != 1 else ''} "
                                 "hidden. Switch to Advanced view (bottom left) to see everything.")
        counts = {k: sum(1 for f in fx if self.bucket(f) == k) for k, _ in self.FILTERS[1:]}
        self.summary.setText(f"{counts['attention']} need attention · {counts['applied']} in place · "
                             f"{counts['optional']} optional · {counts['info']} information only" if fx else "")
        want, text = self.view_filter.currentData(), self.search.text().strip().lower()
        searching = bool(text) or want != "all"
        fx = [f for f in fx if (want == "all" or self.bucket(f) == want)
              and (not text or text in f"{f['title']} {f['summary']} {f['category']}".lower())]
        self.empty.setVisible(not fx and not hidden)
        self.empty.setText("Nothing matches." if searching else "No known fixes apply to this device.")
        cats = {}
        for f in fx:
            cats.setdefault(f["category"], []).append(f)
        order = {c: i for i, c in enumerate(self.CATEGORY_ORDER)}
        rank = {"attention": 0, "optional": 1, "info": 2, "applied": 3}
        for cat in sorted(cats, key=lambda c: (order.get(c, len(order)), c)):
            items = sorted(cats[cat], key=lambda f: (rank[self.bucket(f)], f["level"] != "recommended", f["title"]))
            n = {k: sum(1 for f in items if self.bucket(f) == k) for k in rank}
            bits = ([f"{n['attention']} need attention"] if n["attention"] else []) + \
                   ([f"{n['applied']} in place"] if n["applied"] else []) + \
                   ([f"{n['optional']} optional"] if n["optional"] else []) + \
                   ([f"{n['info']} info"] if n["info"] else [])
            card = Card()
            fold = Collapsible(cat, f"{cat}   ·   " + ", ".join(bits))
            opened = searching or cat in self._open_cats or (n["attention"] and cat not in self._closed_cats)
            fold.set_open(bool(opened))
            fold.on_toggle = lambda on, c=cat: self._toggled(c, on)
            for i, f in enumerate(items):
                if i:
                    fold.body_lay.addWidget(separator())
                w = self._fix_item(f)
                self.fix_widgets[f["id"]] = w
                fold.body_lay.addWidget(w)
            card.add(fold)
            self.list.addWidget(card)

    def _fix_item(self, f: dict) -> QWidget:
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 6, 0, 6)
        col.setSpacing(5)
        done = f["status"] == "applied" and not f.get("failed")
        head = QHBoxLayout()
        head.addWidget(label(f["title"], "h2"), 1)
        applied = f["status"] == "applied"
        unneeded = f["status"] == "not-needed"
        if f["status"] == "conflict":
            head.addWidget(Pill("Conflicts", "warn"))
        elif f.get("failed"):
            head.addWidget(Pill("Failed", "bad"))
        elif unneeded:
            head.addWidget(Pill("Not needed", "muted"))
        elif f["level"] != "advisory":
            if not applied:
                head.addWidget(Pill("Not applied", "muted"))
            head.addWidget(Pill("Applied" if applied else LEVEL[f["level"]][0],
                                "good" if applied else LEVEL[f["level"]][1]))
        else:
            head.addWidget(Pill("Info", "warn"))
        col.addLayout(head)
        if done:                                         # done: the title is enough, details on hover
            box.setToolTip(f["summary"])
        else:
            col.addWidget(label(f["summary"], "muted"))
        if f.get("failed"):
            col.addWidget(label(f"Last attempt: {f['failed']}"))
        if f.get("note"):
            col.addWidget(label(f["note"]))
        if f["steps"] and not done:
            col.addWidget(label(f["steps"]))
        row = QHBoxLayout()
        if f["applicable"] and not applied and not unneeded and f["status"] != "conflict":
            if f.get("choices"):
                combo = QComboBox()
                for ch in f["choices"]:
                    combo.addItem(ch["label"], ch["id"])
                self._choice_boxes[f["id"]] = combo
                row.addWidget(combo)
            row.addWidget(button("Apply", "primary", lambda _=False, fx=f: self.apply(fx)))
        if applied and f["revertable"]:
            row.addWidget(button("Undo", on_click=lambda _=False, fx=f: self.revert(fx)))
        if f["applicable"] and f["level"] == "optional" and f["status"] in ("available", "applied"):
            kb = QCheckBox("Keep applied")
            kb.setToolTip("Apply this fix automatically for everyone, and put it back if an update undoes it.")
            kb.setChecked(f["id"] in (self._auto.get("keep") or []))
            kb.toggled.connect(lambda on, fx=f: self._keep(fx, on))
            row.addWidget(kb)
        if f["id"] in (self._auto.get("declined") or []) and f["level"] == "recommended" and not applied:
            row.addWidget(label("Undone by hand: not applied automatically", "muted"))
        row.addStretch(1)
        if not done:
            lk = QLabel(f"<a href='{f['source']}'>Source</a>")
            lk.setOpenExternalLinks(True)
            row.addWidget(lk)
        if f["reboot"] and not done:
            row.addWidget(label("Needs a restart", "muted"))
        col.addLayout(row)
        return box

    def _run(self, f, action, options=None):
        if f["scope"] == "user":
            ctx = Ctx(Device(), dist.Distro())
            fix = fixes_mod.get(f["id"])
            fn = fix.apply if action == "apply_fix" else fix.revert
            lines = []

            def go():
                from ..fixes import auto
                fn(ctx, lines.append)
                rec = auto.record_manual_apply if action == "apply_fix" else auto.record_manual_revert
                rec(auto.user_state_path(), fix.id)
            self.b.run_local(go, ok=lambda _: self.on_show(), err=self.win.toast)
            return
        args = {"id": f["id"]}
        if options:
            args["options"] = options
        self.win.run_job(f["title"], action, args, lambda ok, msg: self.on_show())

    def apply(self, f):
        box = self._choice_boxes.get(f["id"])
        options = {"choice": box.currentData()} if box is not None else None
        if confirm(self, f["title"], f["summary"],
                   "This changes system files. You'll be asked for your password. You can undo it afterwards.",
                   "Apply"):
            self._run(f, "apply_fix", options)

    def revert(self, f):
        if confirm(self, f["title"], "Undo this fix?", "", "Undo"):
            self._run(f, "revert_fix")


# ------------------------------------------------------------------------------------------ system test

STATUS_PILL = {"ok": ("Pass", "good"), "warn": ("Warning", "warn"), "fail": ("Fail", "bad"), "skip": ("Skipped", "muted")}
PARITY_PILL = {"pass": ("Works", "good"), "warn": ("Warning", "warn"), "fail": ("Doesn't work", "bad"),
               "untested": ("Not tried", "muted")}


class TestPage(Page):
    key, title = "test", "System test"
    subtitle = "Check that your Surface works: automatic checks, plus hands-on tests for the parts you touch."

    def build(self):
        from .. import systemtest
        self.systemtest = systemtest
        self.results: dict[str, dict] = {}
        self.hands_results: dict[str, dict] = {}
        self.stress_result: dict | None = None
        self.running = False
        self._input_result: dict | None = None

        bar = QHBoxLayout()
        self.run_btn = button("Run health check", "primary", self.run_all)
        self.copy_btn = button("Copy report", on_click=self.copy_report)
        self.save_btn = button("Save report…", on_click=self.save_report)
        self.full_btn = button("Full diagnostic report…", on_click=self.full_report)
        for b in (self.run_btn, self.copy_btn, self.save_btn, self.full_btn):
            bar.addWidget(b)
        bar.addStretch(1)
        self.body.addLayout(bar)

        self.summary = Card()
        self.summary_text = label("Not run yet. The health check only reads your system; it changes nothing.", "muted")
        self.summary.add(self.summary_text)
        self.body.addWidget(self.summary)

        self.parity_card = Card("Does it work like Windows?",
                                "The health check plus a few questions only you can answer: sleep, touchpad, sound "
                                "and more. Your answers are remembered and go into the diagnostic report.")
        self.parity_text = label("", "muted")
        self.parity_card.add(self.parity_text)
        prow = QHBoxLayout()
        self.guided_btn = button("Check it with me", "primary", self.guided_check)
        prow.addWidget(self.guided_btn)
        prow.addStretch(1)
        self.parity_card.add_layout(prow)
        self.parity_rows = QVBoxLayout()
        self.parity_card.add_layout(self.parity_rows)
        self.body.addWidget(self.parity_card)
        self._guided_after = False

        self.checks_card = Card("Health check")
        self.rows = QVBoxLayout()
        self.checks_card.add_layout(self.rows)
        self.checks_card.hide()                      # nothing to list until a health check has run
        self.body.addWidget(self.checks_card)
        self.row_widgets: dict[str, Row] = {}

        self.hands_card = Card("Hands-on tests", "These need you: press, plug, listen, look. Nothing is changed.")
        self.hands_rows: dict[str, tuple[Row, QWidget]] = {}
        self.body.addWidget(self.hands_card)

        self.stress_card = Card("Stress test",
                                "Loads the CPU, the graphics chip or both for a short time and watches temperature, clock "
                                "speed, power, fan and throttling, to show whether this Surface holds its speed. It stops by "
                                "itself above 95 °C (92 °C for the graphics chip). Plug in the charger first.")
        self.stress_len = QComboBox()
        for sec in (30, 60, 120):
            self.stress_len.addItem(f"{sec} seconds", sec)
        self.stress_cpu = QCheckBox("CPU")
        self.stress_cpu.setChecked(True)
        self.stress_gpu = QComboBox()
        self.stress_gpu.addItem("No graphics load", "")
        self.stress_gpu.addItem("Built-in Intel graphics", "intel")
        self.stress_text = label("", "muted")
        srow = QHBoxLayout()
        srow.addWidget(self.stress_cpu)
        srow.addWidget(self.stress_gpu)
        srow.addWidget(self.stress_len)
        srow.addWidget(button("Start stress test", on_click=self.run_stress))
        srow.addStretch(1)
        self.stress_card.add_layout(srow)
        self.stress_card.add(self.stress_text)
        self.body.addWidget(self.stress_card)

    # ---- hands-on rows are built once we know the device (Book vs Pro etc.)
    def _build_hands(self, family: str):
        if self.hands_rows:
            return
        tests = [("keyboard", "Keyboard", "Press every key.", self._kb),
                 ("pointer", "Mouse, touchpad and touch", "Move, click, scroll, touch.", self._pointer),
                 ("clicktest", "Touchpad click test", "For missed clicks: what the pad sent, next to what arrived.",
                  self._clicktest),
                 ("speakers", "Speakers", "Play a tone on each side.", self._speakers),
                 ("ports", "Ports", "Plug something into each port and watch it appear.", self._ports),
                 ("camera", "Camera", "Take a test photo.", self._camera)]
        if hands.detach_capable(family):
            tests.append(("detach", "Screen detach" if family == "book" else "Detachable keyboard",
                          "Watches the detach latch and keyboard while you detach and attach it." if family == "book"
                          else "Detach the keyboard cover and attach it again.", self._detach))
        for tid, name, desc, fn in tests:
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            pill = Pill("Not run", "muted")
            hl.addWidget(pill)
            hl.addWidget(button("Start", on_click=lambda f=fn, t=tid, n=name: self._run_hands(f, t, n)))
            row = Row(name, desc, holder)
            self.hands_card.add(row)
            self.hands_rows[tid] = (row, pill)

    def _run_hands(self, factory, tid, name):
        dlg = factory()
        dlg.exec()
        out = dlg.outcome or "skip"
        status = {"ok": "ok", "fail": "fail", "skip": "skip"}[out]
        self.hands_results[tid] = {"id": "hw-" + tid, "title": name, "status": status,
                                   "detail": dlg.note if out != "skip" else "skipped", "hint": "", "goto": None}
        pill = self.hands_rows[tid][1]
        text, tone = STATUS_PILL[status]
        pill.set(text, tone)

    def _kb(self):
        from .handson import KeyboardTest
        return KeyboardTest(self)

    def _pointer(self):
        from .handson import PointerTest
        return PointerTest(self)

    def _clicktest(self):
        from .clicktest import ClickTestDialog
        return ClickTestDialog(self, self.b)

    def _speakers(self):
        from .handson import SpeakerTest
        return SpeakerTest(self)

    def _ports(self):
        from .handson import PortsTest
        return PortsTest(self)

    def _camera(self):
        from .handson import CameraTest
        return CameraTest(self, self.b.run_local)

    def _detach(self):
        from .handson import DetachTest
        fam = (self.win.state or {}).get("device", {}).get("family", "")
        return DetachTest(self, fam)

    def _offer_nvidia(self, st):
        """The NVIDIA choice only exists on a Surface with the separate chip."""
        has = bool(((st or {}).get("book") or {}).get("dgpu"))
        i = self.stress_gpu.findData("nvidia")
        if has and i < 0:
            self.stress_gpu.addItem("NVIDIA graphics", "nvidia")
        elif not has and i >= 0:
            self.stress_gpu.removeItem(i)

    def update_state(self, st):
        self._build_hands(st["device"]["family"])
        self._offer_nvidia(st)

    def on_show(self):
        if self.win.state:
            self._build_hands(self.win.state["device"]["family"])
            self._offer_nvidia(self.win.state)
            self.render_parity()

    # ---- Windows parity
    def _device(self):
        from .. import device as device_mod
        d = (self.win.state or {}).get("device") or {}
        return device_mod.Device(**{k: v for k, v in d.items() if k in device_mod.Device.__dataclass_fields__})

    def render_parity(self):
        from .. import parity
        from . import guided
        dev = self._device()
        answers = guided.load_answers(dev.model)
        while self.parity_rows.count():
            w = self.parity_rows.takeAt(0).widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        if not self.results and not answers:
            self.parity_text.setText("Not checked yet.")
            return
        sc = parity.score(dev, self.results, answers)
        c = sc["counts"]
        self.parity_text.setText(f"{sc['percent']}% of what was tried works: {c['pass']} pass, {c['warn']} warnings, "
                                 f"{c['fail']} fail, {c['untested']} not tried.")
        area = None
        for r in sc["rows"]:
            if r["area"] != area:
                area = r["area"]
                self.parity_rows.addWidget(label(area, "muted"))
            text, tone = PARITY_PILL[r["status"]]
            self.parity_rows.addWidget(Row(r["title"], "" if r["status"] == "pass" else r["why"], Pill(text, tone)))

    def guided_check(self):
        if not self.results:                  # the questions make more sense next to what the checks found
            self._guided_after = True
            self.run_all()
            return
        self._open_guided()

    def _open_guided(self):
        from .. import parity
        from . import guided
        dev = self._device()
        dlg = guided.GuidedCheck(self, parity.questions(dev, self.results), guided.load_answers(dev.model),
                                 lambda item, value: guided.save_answer(dev.model, item, value),
                                 tools=guided.default_tools(self, self.b, dev.family),
                                 helpers=guided.default_helpers(self.b))
        dlg.exec()
        self.render_parity()

    # ---- health check
    def run_all(self):
        if self.running:
            return
        self.running = True
        self.run_btn.setEnabled(False)
        self.results = {}
        self._input_result = None
        getattr(self.win, "check_inputs", lambda: None)()
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.row_widgets = {}
        self.checks_card.show()
        self.summary_text.setText("Running...")
        for cid, title in self.systemtest.TITLES.items():
            row = Row(title, "", Pill("…", "muted"))
            self.rows.addWidget(row)
            self.row_widgets[cid] = row
        ids = list(self.systemtest.TITLES)
        self._next_check(ids, 0)

    def _next_check(self, ids, i):
        if i >= len(ids):
            self._finish()
            return

        def got(res):
            self._show(res)
            self._next_check(ids, i + 1)

        def failed(msg):
            self._show({"id": ids[i], "title": self.systemtest.TITLES[ids[i]], "status": "skip",
                        "detail": msg, "hint": "", "goto": None})
            self._next_check(ids, i + 1)
        self.b.call("run_test", {"id": ids[i]}, ok=got, err=failed)

    def _show(self, res):
        if res["id"] == "input":                     # the service can't see KDE's switches; this window can
            self._input_result = res
            res = inputswitch.annotate(res, getattr(self.win, "inputs_off", None))
        self.results[res["id"]] = res
        row = self.row_widgets.get(res["id"])
        if not row:
            return
        text, tone = STATUS_PILL[res["status"]]
        pill = row.control
        pill.set(text, tone)
        desc = res["detail"] + (f"\n→ {res['hint']}" if res["hint"] and res["status"] in ("warn", "fail") else "")
        row.set_desc(desc)
        if res["id"] == "input":
            self._offer_turn_on(row, res.get("fix") == "inputs_on")

    def _offer_turn_on(self, row, wanted: bool):
        have = getattr(row, "fix_button", None)
        if wanted and have is None:
            row.fix_button = button("Turn it on", "primary", self.win.turn_inputs_on)
            row.layout().addWidget(row.fix_button, 0, Qt.AlignmentFlag.AlignVCenter)
        elif not wanted and have is not None:
            have.hide()
            have.deleteLater()
            row.fix_button = None

    def inputs_changed(self):
        """A switch was found off, or has been turned back on, since the health check ran."""
        if self._input_result and "input" in self.row_widgets:
            self._show(self._input_result)
            if not self.running:
                self._summarize()

    def _finish(self):
        self.running = False
        self.run_btn.setEnabled(True)
        self.run_btn.setText("Run again")
        self._summarize()
        self.render_parity()
        if self._guided_after:
            self._guided_after = False
            self._open_guided()

    def _summarize(self):
        s = self.systemtest.summarize(list(self.results.values()))
        c = s["counts"]
        verdict = {"ok": "Everything checked out.", "warn": "Mostly fine, with some things to look at.",
                   "fail": "Something needs attention."}[s["verdict"]]
        self.summary_text.setText(f"{verdict}  {c['ok']} passed · {c['warn']} warnings · {c['fail']} failed · "
                                  f"{c['skip']} skipped")
        self.summary_text.setObjectName("")
        self.summary_text.setStyleSheet("")

    # ---- stress
    def run_stress(self):
        from .. import gpuburn
        secs = self.stress_len.currentData()
        cpu, gpu = self.stress_cpu.isChecked(), self.stress_gpu.currentData()
        if not cpu and not gpu:
            self.win.toast("Pick the CPU, a graphics chip, or both.")
            return
        what = " and ".join((["every CPU core"] if cpu else []) + ([self.stress_gpu.currentText()] if gpu else []))
        if not confirm(self, "Run the stress test?",
                       f"This pushes {what} to the limit for {secs} seconds. The fan will spin up and the device "
                       "will get warm. It stops by itself when it gets too hot.",
                       "Plug in the charger first. Save your work, since the device may feel sluggish while it runs.",
                       "Start"):
            return
        proc = info = None
        if gpu:
            try:
                proc, info = gpuburn.start(secs + 10, gpu)
            except OSError as e:
                self.stress_text.setText(f"Couldn't start the graphics load: {e}")
                return

        def done(ok, msg):
            if proc is not None:
                proc.terminate()
            if not ok:
                self.stress_text.setText("Couldn't run: " + msg)
                return
            import json as _json
            self.stress_result = _json.loads(msg)
            r = self.stress_result
            note = gpuburn.verdict(gpu, info or {}) if gpu else ""
            if note:
                r["summary"] += " " + note
                if r["status"] == "ok":
                    r["status"] = "warn"
            self.stress_text.setText(f"{STATUS_PILL[r['status']][0]}: {r['summary']}")
        self.win.run_job("Stress test", "stress_test", {"seconds": secs, "cpu": cpu, "gpu": gpu}, done)

    # ---- report
    def _all_results(self) -> list[dict]:
        order = list(self.systemtest.TITLES)
        out = [self.results[i] for i in order if i in self.results]
        out += list(self.hands_results.values())
        return out

    def report(self) -> str:
        d = (self.win.state or {}).get("device", {})
        dev = {"model": d.get("model", "?"), "kernel": d.get("kernel", "?"), "distro": self.win.distro_name}
        stress = ({"summary": self.stress_result["summary"]} if self.stress_result else None)
        return self.systemtest.report_text(self._all_results(), dev, stress)

    def copy_report(self):
        from PyQt6.QtWidgets import QApplication
        if not self._all_results():
            self.win.toast("Run the health check or a hands-on test first.")
            return
        QApplication.clipboard().setText(self.report())
        self.win.toast("Report copied. Paste it into a bug report or message.")

    def full_report(self):
        """Every check, the Windows-parity score, every fix and the sleep log, as one file to send in."""
        from PyQt6.QtWidgets import QFileDialog
        from .. import diag, errorlog
        from . import guided
        dev = self._device()
        name = diag.default_name(dev)

        def got(text):
            # the background service cannot see this window's own error log, so it is added here
            mine = errorlog.render(errorlog.entries(limit=10)) or "(none)"
            text = text + "\n" + diag.section("ERRORS SEEN BY THE WINDOW", mine)
            text = text + "\n" + diag.section("INPUT DEVICE SWITCHES (KDE)", inputswitch.report)
            path, _ = QFileDialog.getSaveFileName(self, "Save diagnostic report", str(Path.home() / name), "Text files (*.txt)")
            if path:
                Path(path).write_text(text)
                self.win.toast(f"Saved to {path}")
        self.win.toast("Running every check. This takes a few seconds.")
        self.b.call("get_diagnostics", {"answers": guided.load_answers(dev.model)}, ok=got,
                    err=lambda m: self.win.toast(f"The report failed: {m}"))

    def save_report(self):
        from PyQt6.QtWidgets import QFileDialog
        if not self._all_results():
            self.win.toast("Run the health check or a hands-on test first.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save report", str(Path.home() / "surface-system-test.txt"),
                                              "Text files (*.txt)")
        if path:
            Path(path).write_text(self.report())
            self.win.toast(f"Saved to {path}")


# ------------------------------------------------------------------------------------------ software

class SoftwarePage(Page):
    iso_progress = pyqtSignal(int, int)
    key, title = "software", "Software & Updates"
    subtitle = "Install the Surface kernel and drivers, and keep them up to date."

    def build(self):
        self.banner_box = QVBoxLayout()
        self.body.addLayout(self.banner_box)
        self.sys = Card("System")
        self.sys_rows = QVBoxLayout()
        self.sys.add_layout(self.sys_rows)
        self.body.addWidget(self.sys)

        self.comp = Card("Drivers and tools")
        self.comp_rows = QVBoxLayout()
        self.comp.add_layout(self.comp_rows)
        self.body.addWidget(self.comp)

        self.upd = Card("Updates")
        self.upd_text = label("Not checked yet.", "muted")
        self.upd.add(self.upd_text)
        r = QHBoxLayout()
        self.check_btn = button("Check for updates", on_click=self.check)
        self.update_btn = button("Update all", "primary", self.update_all)
        self.update_btn.setVisible(False)
        self.repo_btn = button("Set up repository", "primary", self.setup_repo)
        self.repo_btn.setVisible(False)
        r.addWidget(self.repo_btn)
        r.addWidget(self.check_btn)
        r.addWidget(self.update_btn)
        r.addStretch(1)
        self.upd.add_layout(r)
        self.body.addWidget(self.upd)

        new = Card("What's new")
        new.add(label("What changed in this app, and in the linux-surface kernel.", "muted"))
        nr = QHBoxLayout()
        nr.addWidget(button("App changes", on_click=self.show_app_changes))
        nr.addWidget(button("Kernel changes", on_click=self.show_kernel_changes))
        nr.addStretch(1)
        new.add_layout(nr)
        self.body.addWidget(new)

        self.krn = Card("Kernel and rolling back")
        self.krn.add(label("If an update breaks something (a dead keyboard, no Wi-Fi, a black screen), start an older "
                           "kernel. Old kernels stay installed, and the choice sticks across later updates until you "
                           "go back to the newest.", "muted"))
        self.krn_rows = QVBoxLayout()
        self.krn.add_layout(self.krn_rows)
        self.krn_note = label("", "muted")
        self.krn.add(self.krn_note)
        self.body.addWidget(self.krn)

        au = Card("Automatic updates")
        self.au_on = Toggle()
        self.au_on.clicked.connect(lambda on: self.act("set_updates", {"enabled": on}, ok=lambda _: self.load_updates()))
        au.add(Row("Install updates by itself", "Only Surface parts, in the background and without a password: after start-up, at login, after "
                   "waking and every 12 hours. You get a notification, and it never restarts for you.", self.au_on))
        self.au_parts = {}
        for key, title, desc in (("app", "Surface Companion", "New releases from GitHub, checksum checked."),
                                 ("surface", "linux-surface packages",
                                  "The Surface kernel and drivers you have installed. Nothing else on your system.")):
            t = self.au_parts[key] = Toggle()
            t.clicked.connect(lambda on, k=key: self.act("set_updates", {"parts": {k: on}},
                                                         ok=lambda _: self.load_updates()))
            au.add(Row(title, desc, t))
        self.au_now = label("", "muted")
        self.au_now.hide()
        au.add(self.au_now)
        self.au_bar = QProgressBar()
        self.au_bar.setTextVisible(False)
        self.au_bar.setMaximumHeight(8)
        self.au_bar.hide()
        au.add(self.au_bar)
        self.au_poll = QTimer(self, interval=2000)
        self.au_poll.timeout.connect(self.load_updates)
        self.au_last = label("", "muted")
        au.add(self.au_last)
        au.add(button("Update now", on_click=lambda: self.act("run_updates_now", ok=lambda _: (
            self.win.toast("Updating in the background. Progress shows here, and you'll be told when it's done."),
            self.au_poll.start()))))
        au.add(separator())
        self.temp_alert = Toggle()
        self.temp_alert.setChecked(prefs.get("temp_alert", True))
        self.temp_alert.clicked.connect(lambda on: prefs.put("temp_alert", on))
        au.add(Row("High temperature warning", "A notification when the CPU stays at 90 °C or more for a minute.",
                   self.temp_alert))
        self.body.addWidget(au)

        pw = Card("Password")
        self.pw_off = Toggle()
        self.pw_off.clicked.connect(lambda on: self.act("set_password_prompts", {"ask": not on},
                                                        ok=lambda _: self.load_password()))
        pw.add(Row("Don't ask for my password", "Turning this on asks once, then this app never asks you again. Any "
                   "program running under your account could then make the same system changes without asking.",
                   self.pw_off))
        self.body.addWidget(pw)

        self.prep = self.adv(Card("Prepare another Surface"))
        self.prep.add(label("Makes a folder to put on a USB stick next to your distribution's installer. After you install "
                            "your distribution on the other Surface, run its script to add the Surface kernel and drivers "
                            "(and this app). It doesn't change the installer.", "muted"))
        self.prep_model, self.prep_family = QComboBox(), QComboBox()
        for m in usbkit.MODELS:
            self.prep_model.addItem(m, m)
        self.prep_model.setCurrentIndex(max(0, self.prep_model.findData("Surface Book 2")))
        for k, v in usbkit.FAMILIES.items():
            self.prep_family.addItem(v, k)
        self.prep_app = QCheckBox("Include the Surface Companion app (downloads the latest release, Debian family)")
        self.prep_app.setChecked(True)
        self.prep.add(Row("Surface model", "", self.prep_model))
        self.prep.add(Row("Distribution on it", "", self.prep_family))
        self.prep.add(self.prep_app)
        self.prep_btn = button("Create setup folder…", on_click=self.prepare)
        self.prep.add(self.prep_btn)
        self.body.addWidget(self.prep)

        self.usb = self.adv(Card("Write an installer to a USB stick"))
        self.usb.add(Banner("<b>This erases everything on the stick you choose.</b> Only USB sticks are offered; your "
                            "computer's own drives never are.", "bad"))
        self.usb.add(label("Download the newest Kubuntu from here, or pick an installer image (.iso) you already have, "
                           "then the stick to put it on. The stick is checked against the image after writing.", "muted"))
        self.usb_iso = ""
        self.iso_which = QComboBox()
        self.iso_which.addItem("Newest Kubuntu", False)
        self.iso_which.addItem("Newest long-term-support Kubuntu", True)
        self.iso_get = button("Download…", on_click=self.download_iso)
        self.iso_progress.connect(self._iso_progress)
        dr = QHBoxLayout()
        dr.addWidget(self.iso_which, 1)
        dr.addWidget(self.iso_get)
        self.usb.add_layout(dr)
        self.usb_iso_label = label("No image chosen.", "muted")
        self.usb_pick = button("Choose image…", on_click=self.pick_iso)
        r = QHBoxLayout()
        r.addWidget(self.usb_pick)
        r.addWidget(self.usb_iso_label, 1)
        self.usb.add_layout(r)
        self.usb_add = button("Add Surface setup to this Kubuntu image", on_click=self.build_media)
        self.usb_add.setEnabled(False)
        self.usb.add(self.usb_add)
        self.usb.add(label("Makes a new copy of a Kubuntu 26.04 or newer image with the Surface kernel and this app on it. After "
                           "installing, a popup at first login sets them up with one password. Needs an internet "
                           "connection, about 6 GB free and a few minutes.", "muted"))
        self.usb_sha = QLineEdit()
        self.usb_sha.setPlaceholderText("SHA-256 from the download page (optional)")
        self.usb.add(self.usb_sha)
        self.usb_drive = QComboBox()
        self.usb_drive.currentIndexChanged.connect(self._usb_ready)
        self.usb_refresh = button("Refresh", on_click=self.refresh_usb)
        r2 = QHBoxLayout()
        r2.addWidget(self.usb_drive, 1)
        r2.addWidget(self.usb_refresh)
        self.usb.add_layout(r2)
        self.usb_hidden = label("", "muted")
        self.usb_hidden.hide()
        self.usb.add(self.usb_hidden)
        self.usb_write = button("Write to USB…", "danger", self.write_usb)
        self.usb_write.setEnabled(False)
        self.usb.add(self.usb_write)
        self.body.addWidget(self.usb)

        self.diag = self.adv(Card("Support"))
        self.diag.add(label("Collect a diagnostics bundle (device info, kernel messages, loaded drivers) to attach "
                            "to a bug report. Nothing is uploaded.", "muted"))
        self.diag.add(button("Create diagnostics bundle", on_click=self.diagnostics))
        self.body.addWidget(self.diag)
        self.data = None

    def prepare(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose the USB stick (or any folder) for the setup files")
        if not folder:
            return
        model, family, app = self.prep_model.currentData(), self.prep_family.currentData(), self.prep_app.isChecked()
        self.prep_btn.setEnabled(False)
        lines: list[str] = []

        def done(info):
            self.prep_btn.setEnabled(True)
            self.win.toast(f"Setup folder written to {info['folder']}")

        def failed(msg):
            self.prep_btn.setEnabled(True)
            self.win.toast(str(msg))
        self.b.run_local(lambda: usbkit.build_bundle(folder, model, family, app, lines.append), ok=done, err=failed)

    # -- write an installer image to a USB stick
    def pick_iso(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose the installer image", "", "Disk images (*.iso *.img);;All files (*)")
        if not path:
            return
        self.usb_iso = path
        self.usb_add.setEnabled(True)
        self.usb_iso_label.setText(Path(path).name)
        self._usb_ready()

    def download_iso(self):
        folder = QFileDialog.getExistingDirectory(self, "Where should the image be saved?", str(Path.home() / "Downloads"))
        if not folder:
            return
        lts = bool(self.iso_which.currentData())
        self.iso_get.setEnabled(False)
        self.usb_pick.setEnabled(False)
        self.usb_iso_label.setText("Looking for the newest release…")

        def work():
            rel = isofetch.pick(isofetch.releases(), lts)
            self.usb_iso_label.setText(f"Downloading {rel.label}…")
            return isofetch.download(rel, folder, lambda line: None, lambda a, b: self.iso_progress.emit(a, b))

        def done(path):
            self.iso_get.setEnabled(True)
            self.usb_pick.setEnabled(True)
            self.usb_iso = path
            self.usb_add.setEnabled(True)
            self.usb_iso_label.setText(Path(path).name + " (downloaded and checked)")
            self._usb_ready()

        def failed(msg):
            self.iso_get.setEnabled(True)
            self.usb_pick.setEnabled(True)
            self.usb_iso_label.setText("No image chosen." if not self.usb_iso else Path(self.usb_iso).name)
            notify(self, "The download didn't work", msg)
        self.b.run_local(work, ok=done, err=failed)

    def _iso_progress(self, got: int, total: int):
        if total:
            self.usb_iso_label.setText(f"Downloading… {got * 100 // total}% ({got // 1024 ** 2} of {total // 1024 ** 2} MB)")

    def build_media(self):
        source = Path(self.usb_iso)
        target = source.with_name(source.stem + "-surface.iso")
        self.usb_add.setEnabled(False)
        self.usb_write.setEnabled(False)
        self.usb_iso_label.setText("Building the image. This takes a few minutes…")

        def built(path):
            self.usb_iso = path
            self.usb_sha.clear()              # a checksum typed for the original doesn't fit the new image
            self.usb_iso_label.setText(Path(path).name + " (ready to write)")
            self._usb_ready()

        def failed(msg):
            self.usb_iso_label.setText(source.name)
            self.usb_add.setEnabled(True)
            self._usb_ready()
            notify(self, "The image couldn't be built", msg)

        self.b.run_local(lambda: installmedia.build(str(source), str(target), lambda line: None), ok=built, err=failed)

    def refresh_usb(self):
        self.b.call("list_usb_drives", ok=self._got_usb, err=self.win.toast)

    def _got_usb(self, drives):
        self.usb_drive.blockSignals(True)
        self.usb_drive.clear()
        hidden = []
        for d in drives:
            if d["eligible"]:
                self.usb_drive.addItem(f"{d['name']} · {d['size'] / 1024 ** 3:.0f} GB · {d['path']}", d)
            else:
                hidden.append(f"{d['path']} ({'; '.join(d['reasons'])})")
        self.usb_drive.blockSignals(False)
        self.usb_hidden.setVisible(bool(hidden))
        self.usb_hidden.setText("Not offered: " + ", ".join(hidden))
        if not self.usb_drive.count():
            self.usb_drive.addItem("No USB stick found. Plug one in and press Refresh.", None)
        self._usb_ready()

    def _usb_ready(self, *_):
        self.usb_write.setEnabled(bool(self.usb_iso) and self.usb_drive.currentData() is not None)

    def write_usb(self):
        d = self.usb_drive.currentData()
        if not (self.usb_iso and d):
            return
        text, ok = QInputDialog.getText(
            self, "Erase this USB stick?",
            f"Everything on {d['name']} ({d['size'] / 1024 ** 3:.0f} GB, {d['path']}) will be erased and replaced with "
            f"{Path(self.usb_iso).name}.\n\nType {d['path']} to confirm:")
        if not ok or text.strip() != d["path"]:
            if ok:
                self.win.toast("That wasn't the drive name, so nothing was written.")
            return
        self.win.run_job("Writing the installer", "write_installer",
                         {"iso": self.usb_iso, "device": d["path"], "confirm": d["path"],
                          "sha256": self.usb_sha.text().strip().lower()},
                         lambda ok_, msg: self.refresh_usb())

    def load_password(self):
        self.b.call("get_password_prompts", ok=lambda r: self.pw_off.setChecked(not r["ask"]), err=lambda m: None)

    def load_updates(self):
        self.b.call("get_updates", ok=self.show_updates, err=lambda m: None)

    def show_updates(self, s: dict):
        self.au_on.setChecked(s["enabled"])
        for k, t in self.au_parts.items():
            t.setChecked(s["parts"].get(k, False))
            t.setEnabled(s["enabled"])
        run = s.get("running")
        if run and time.time() - run.get("t", 0) < 1800:          # an older mark means the run died without clearing it
            pct = run.get("percent")
            self.au_now.setText("Updating now: " + run["text"] + (f" ({pct}%)" if pct is not None else "") + "…")
            self.au_bar.setRange(0, 100 if pct is not None else 0)
            if pct is not None:
                self.au_bar.setValue(pct)
            self.au_now.show()
            self.au_bar.show()
            self.au_poll.start()
        else:
            self.au_now.hide()
            self.au_bar.hide()
            self.au_poll.stop()
        r = s.get("result")
        if not r:
            self.au_last.setText("Not run yet.")
            return
        told = updates.describe(r)
        self.au_last.setText(f"Last run {time.strftime('%d %b %H:%M', time.localtime(r['t']))}: "
                             + (told[1] if told else "everything was up to date.")
                             + "".join(f"\nSkipped a software source: {w}" for w in r.get("warnings", [])))

    def show_app_changes(self):
        ChangelogDialog(self, "What changed in Surface Companion", changelog.app_text).exec()

    def show_kernel_changes(self):
        running = (self.data or {}).get("system", {}).get("kernel", "") if isinstance(getattr(self, "data", None), dict) else ""
        ChangelogDialog(self, "What changed in the linux-surface kernel",
                        lambda: changelog.kernel_text(changelog.kernel_history(), running),
                        "From the linux-surface project's commit titles, grouped under the release that first shipped "
                        "them. The project publishes no other release notes.").exec()

    def load_kernels(self):
        self.b.call("get_kernels", ok=self.show_kernels, err=lambda m: None)

    def show_kernels(self, k: dict):
        while self.krn_rows.count():
            w = self.krn_rows.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.krn.setVisible(len(k["kernels"]) > 1)
        for e in k["kernels"][:6]:
            tags = [t for t, on in (("running now", e["running"]), ("chosen to start", e["pinned"]),
                                    ("newest", e["newest"])) if on]
            if e["pinned"] or (not k["pinned"] and e["newest"]):
                ctl = Pill("Starts at boot", "good")
            elif k["can_pin"]:
                ctl = button("Start this one", on_click=lambda rel=e["release"]: self.pin_kernel(rel))
            else:
                ctl = Pill("Pick it in the boot menu", "muted")
            self.krn_rows.addWidget(Row(e["release"], ", ".join(tags), ctl))
        if k["pinned"]:
            self.krn_rows.addWidget(button("Go back to starting the newest kernel", on_click=self.unpin_kernel))
        boots, run = k.get("boots", ""), k.get("running", "")
        if boots and run and boots != run:
            self.krn_rows.insertWidget(0, Banner(f"You are running <b>{run}</b>, but <b>{boots}</b> will start next time. "
                                                 "Restart to switch.", "warn"))
        old = k.get("removable", [])
        if old:
            self.krn_rows.addWidget(button(f"Delete {len(old)} old kernel{'s' if len(old) != 1 else ''}",
                                           on_click=lambda: self.remove_kernels(old)))
        self.krn_note.setVisible(not k["can_pin"])
        self.krn_note.setText("" if k["can_pin"] else
                              "This system can't change the starting kernel from here. Hold Shift while it starts, "
                              "open Advanced options and pick the older kernel.")

    def pin_kernel(self, release: str):
        if confirm(self, f"Start {release} from now on?",
                   "Updates will still install newer kernels, but they won't start until you go back to the newest.",
                   "Restart afterwards to use it. You will be asked for your password.", "Use this kernel"):
            self.win.run_job("Choosing the kernel", "pin_kernel", {"release": release},
                             lambda ok, m: self.load_kernels())

    def remove_kernels(self, old: list[str]):
        if confirm(self, f"Delete {len(old)} old kernel{'s' if len(old) != 1 else ''}?",
                   "These are removed from the disk:\n" + "\n".join(old),
                   "The running kernel, the one chosen to start and the two newest of each kind are kept. "
                   "You will be asked for your password.", "Delete", danger=True):
            self.win.run_job("Deleting old kernels", "remove_kernels", {"releases": old},
                             lambda ok, m: self.load_kernels())

    def unpin_kernel(self):
        self.win.run_job("Choosing the kernel", "unpin_kernel", {}, lambda ok, m: self.load_kernels())

    def on_show(self):
        self.load_password()
        self.load_updates()
        self.load_kernels()
        self.b.call("get_software", ok=self.render, err=self.win.toast)
        if self.win.advanced:
            self.refresh_usb()

    def render(self, d):
        self.data = d
        self.win.software = d
        for lay in (self.sys_rows, self.comp_rows, self.banner_box):
            while lay.count():
                w = lay.takeAt(0).widget()
                if w:
                    w.deleteLater()
        distro, sysd = d["distro"], d["system"]
        asm = d.get("assessment", {"level": "supported", "reasons": []})
        can_setup = distro["family"] in ("debian", "fedora", "arch") and not distro["immutable"] \
            and asm["level"] != "blocked"
        if asm["level"] == "unsupported":
            self.banner_box.addWidget(Banner(
                "<b>Unsupported system.</b> You can still install the Surface software here, but it is at your own "
                "risk. You will see a full warning and have to confirm before anything runs.", "bad"))
        elif asm["level"] == "blocked":
            self.banner_box.addWidget(Banner("<b>Can't install on this system.</b><br>" + "<br>".join(asm["reasons"]),
                                             "bad"))
        if not sysd["repo"] and can_setup and any(c["installed"] for c in d["components"]):
            self.banner_box.addWidget(Banner(
                "<b>The linux-surface repository isn't set up.</b> You have Surface packages installed, but this "
                "system can't see new releases of them. Use “Set up repository” below.", "bad"))
        if sysd["tlp"]:
            self.banner_box.addWidget(Banner("TLP is running. The linux-surface project warns it can slow Surface "
                                             "devices down.", "warn"))
        self.sys_rows.addWidget(Row("Running kernel", sysd["kernel"],
                                    Pill("linux-surface" if sysd["surface_kernel"] else "Standard kernel",
                                         "good" if sysd["surface_kernel"] else "muted")))
        if sysd["repo"]:
            repo_ctl = Pill("Set up", "good")
            repo_desc = ""
        else:
            repo_ctl = button("Set up repository", "primary", self.setup_repo) if can_setup else Pill("Not set up", "bad")
            repo_desc = ("Without it, new Surface kernels and drivers can't be found, so updates will never show up. "
                         + ("The file /etc/apt/sources.list.d/linux-surface.list exists but is empty, which "
                            "usually happens after a distribution upgrade." if sysd.get("repo_leftover") else ""))
        self.sys_rows.addWidget(Row("linux-surface repository", repo_desc.strip(), repo_ctl))
        sb = sysd["secure_boot"]
        self.sys_rows.addWidget(Row("Secure Boot", "",
                                    Pill(sb.title(), "good" if sb == "enabled" else "muted")))
        for c in d["components"]:
            if not c["installable"] and c["reason"].startswith("Only for Surface Book"):
                continue
            svc = c.get("services")
            if c["installed"] and svc and not svc["running"]:
                ctl = button("Enable services", "primary", lambda cid=c["id"]: self.win.install([cid]))
            elif c["installed"]:
                ctl = Pill(f"Installed {c['installed'][:18]}", "good")
            elif c["installable"]:
                ctl = button("Install", "primary", lambda cid=c["id"]: self.win.install([cid]))
            else:
                ctl = Pill("Unavailable", "muted")
            desc = c["why"] if c["installable"] or not c["reason"] else c["reason"]
            if svc:
                st = svc["state"]
                bits = [f"{u.removesuffix('.service')}: {v}" for u, v in st["system"].items()]
                bits += [f"{u.removesuffix('.service')} ({user}): {v}" for user, per in st["user"].items() for u, v in per.items()]
                desc += "\n" + " · ".join(bits)
            self.comp_rows.addWidget(Row(c["title"], desc, ctl))
        nv = d.get("nvidia") or {}
        if nv.get("present"):
            drv = nv.get("loaded")
            ctl = Pill("Installed", "good") if drv == "nvidia" else button("Install…", "primary", self.win.install_nvidia)
            self.comp_rows.addWidget(Row("NVIDIA graphics driver",
                                         "NVIDIA's own driver for the discrete GPU: full speed and CUDA. "
                                         + ("Currently using the open 'nouveau' driver." if drv == "nouveau" else ""), ctl))
        row = QHBoxLayout()
        wrap = QWidget()
        wrap.setLayout(row)
        row.setContentsMargins(0, 8, 0, 0)
        row.addWidget(button("Install everything recommended", on_click=self.install_recommended))
        row.addStretch(1)
        self.comp_rows.addWidget(wrap)

    def install_recommended(self):
        ids = ["kernel", "iptsd", "libwacom", "secureboot"]
        if self.win.state and self.win.state["device"]["family"] == "book":
            ids.append("dtx")
        self.win.install([i for i in ids if i in {c["id"] for c in self.data["components"] if c["installable"] and not c["installed"]}])

    def setup_repo(self):
        if confirm(self, "Set up the linux-surface repository?",
                   "This adds the project's package repository and signing key so Surface kernels and drivers can be "
                   "installed and updated.", "The key is checked against the published fingerprint before it is "
                   "trusted. You will be asked for your password.", "Set up"):
            self.win.run_job("Setting up repository", "setup_repo", {},
                             lambda ok, m: (self.on_show(), self.check() if ok else None))

    def check(self):
        self.check_btn.setEnabled(False)
        self.upd_text.setText("Checking...")

        def done(ok, msg):
            self.check_btn.setEnabled(True)
            import json
            res = json.loads(msg) if ok else {"updates": [], "warnings": [msg]}
            ups, warns = res["updates"], res["warnings"]
            self.win.updates = ups
            lines = [f"⚠ {w}" for w in warns]
            if ups:
                lines += [f"{u['name']}  {u['installed']} → {u['available']}" for u in ups]
            elif not warns:
                lines.append("Everything Surface-related is up to date.")
            elif ok:
                lines.append("No updates could be found.")
            self.upd_text.setText("\n".join(lines))
            self.update_btn.setVisible(bool(ups))
            self.repo_btn.setVisible(any("not set up" in w for w in warns))
        self.b.call("check_updates", ok=lambda r: self.b.track(r["job"], lambda l: None, done) if isinstance(r, dict) and "job" in r else done(True, '{"updates": [], "warnings": []}'),
                    err=lambda m: done(False, m))

    def update_all(self):
        pkgs = [u["name"] for u in self.win.updates]
        detail = ("Updates:\n" + "\n".join(pkgs))
        if self.data["distro"]["family"] == "arch":
            detail += "\n\nArch can't update single packages, so the whole system is updated."
        if confirm(self, "Install updates?", f"{len(pkgs)} package(s) will be updated.", detail, "Update"):
            self.win.run_job("Updating", "apply_updates", {"pkgs": pkgs}, lambda ok, m: self.check())

    def diagnostics(self):
        self.win.run_job("Diagnostics", "diagnostics", {},
                         lambda ok, msg: None)


class AboutPage(Page):
    key, title = "about", "About"
    subtitle = "Which versions are running, what is installed, and the log of anything that went wrong."

    def build(self):
        self.newer_btn = button("Update now", "primary", on_click=self.install_update)
        self.newer = Banner("", "accent", [self.newer_btn])
        self.newer.hide()
        self.body.addWidget(self.newer)
        self.mismatch = Banner("", "warn", [button("Restart the service", "primary", on_click=self._restart_service)])
        self.mismatch.hide()
        self.body.addWidget(self.mismatch)

        self.app_card = Card("Surface Companion")
        self.app_rows = QVBoxLayout()
        self.app_card.add_layout(self.app_rows)
        ar = QHBoxLayout()
        ar.addWidget(button("What's new in this version", on_click=lambda: ChangelogDialog(
            self, "Surface Companion", lambda: changelog.app_text()).exec()))
        ar.addWidget(button("Copy all version info", on_click=self.copy_info))
        ar.addStretch(1)
        self.app_card.add_layout(ar)
        self.app_card.add(label("An unofficial, community-made app. It is not made or supported by Microsoft. "
                                "Source code, issues and releases: https://github.com/Madmaxx636/surface-companion", "muted"))
        self.channel_box = QComboBox()
        self.channel_box.addItem("Stable (milestone releases)", "stable")
        self.channel_box.addItem("Beta (every fix as it is made)", "beta")
        self.channel_box.activated.connect(self._channel_picked)
        self.channel_row = Row("Update channel", "Stable only gets releases that have been tested and checked. Beta "
                               "gets every build, hotfixes first, and can have rough edges.", self.channel_box)
        self.app_card.add(separator())
        self.app_card.add(self.channel_row)
        self.body.addWidget(self.app_card)

        self.sys_card = Card("This computer")
        self.sys_rows = QVBoxLayout()
        self.sys_card.add_layout(self.sys_rows)
        self.body.addWidget(self.sys_card)

        self.parts_card = Card("Installed Surface software")
        self.parts_rows = QVBoxLayout()
        self.parts_card.add_layout(self.parts_rows)
        self.body.addWidget(self.parts_card)

        self.fix_card = Card("Fixes")
        self.fix_summary = label("", "muted")
        self.fix_card.add(self.fix_summary)
        self.fix_rows = QVBoxLayout()
        self.fix_card.add_layout(self.fix_rows)
        self.fix_card.add(button("Open the Fixes page", on_click=lambda: self.win.goto("fixes")))
        self.body.addWidget(self.fix_card)

        self.bug = Card("Bug log")
        self.bug.add(label("Every error the app runs into is written here, with your user name, computer name and home "
                           "folder taken out. Nothing is sent anywhere: copy or save the report and attach it to a bug "
                           "report yourself.", "muted"))
        self.bug_status = label("", "muted")
        self.bug.add(self.bug_status)
        br = QHBoxLayout()
        for text, fn in (("View", self.bug_view), ("Copy report", self.bug_copy), ("Save report…", self.bug_save),
                         ("Clear", self.bug_clear)):
            br.addWidget(button(text, on_click=fn))
        br.addStretch(1)
        self.bug.add_layout(br)
        self.body.addWidget(self.bug)
        self.info: dict = {}

    @staticmethod
    def _fill(box: QVBoxLayout, rows: list[tuple[str, str]]):
        while box.count():
            w = box.takeAt(0).widget()
            if w:
                w.setParent(None)                 # gone at once, not at the next event-loop turn
                w.deleteLater()
        for name, value in rows:
            box.addWidget(Row(name, "", label(value or "—", "muted")))

    def on_show(self):
        from .. import __version__
        self.info = {"app": __version__}
        self._fill(self.app_rows, [("App version", __version__), ("Background service", "checking…")])
        self.newer.hide()
        self.b.call("app_update_status", ok=self._got_newer, err=lambda m: None)
        self.b.call("get_about", ok=self._got_about, err=lambda m: None)
        self.b.call("get_software", ok=self._got_software, err=lambda m: None)
        self.refresh_bug_status()

    def _restart_service(self):
        self.b.restart_service(ok=lambda _: self.on_show(),
                               err=lambda m: self.win.toast(f"Could not restart the service: {m}. A restart of the "
                                                            "computer does the same."))

    def _channel_picked(self, i: int):
        chan = self.channel_box.itemData(i)
        self.b.call("set_update_channel", {"channel": chan},
                    ok=lambda _: (self.win.toast("Update channel: " + ("Beta" if chan == "beta" else "Stable")),
                                  self.b.call("app_update_status", ok=self._got_newer, err=lambda m: None)),
                    err=lambda m: self.win.toast(f"Could not change the update channel: {m}"))

    def _got_newer(self, d: dict):
        if isinstance(d, dict) and d.get("channel"):
            self.channel_box.setCurrentIndex(max(0, self.channel_box.findData(d["channel"])))
        if not isinstance(d, dict) or not d.get("available"):
            self.newer.hide()
            return
        if d.get("installable"):
            self.newer.set_text(f"Surface Companion {d['latest']} is available (you have {d['current']}).")
            self.newer_btn.setEnabled(True)
            self.newer_btn.show()
        else:
            self.newer.set_text(f"Surface Companion {d['latest']} is available (you have {d['current']}). "
                                "Download it from https://github.com/Madmaxx636/surface-companion/releases")
            self.newer_btn.hide()
        self.newer.show()

    def install_update(self):
        self.newer_btn.setEnabled(False)

        def started(_):
            self.newer.set_text("Installing the new version. The window closes its service for a moment; reopen the app "
                                "when it has finished.")
        self.b.call("install_app_update", ok=started,
                    err=lambda m: (self.newer_btn.setEnabled(True), self.win.toast(f"Could not start the update: {m}")))

    def _got_about(self, d: dict):
        from .. import __version__
        self.info.update(d)
        svc = d.get("daemon_version", "?")
        self._fill(self.app_rows, [("App version", __version__), ("Background service", svc),
                                   ("Python", d.get("python", "")), ("Qt", self._qt())])
        stale = svc != __version__
        self.mismatch.setVisible(stale)
        if stale:
            self.mismatch.set_text(f"The window is version {__version__} but the background service is still {svc}.")
        fx = d.get("fixes", [])
        counts = {k: sum(1 for f in fx if f["status"] == k) for k in ("applied", "available", "conflict", "unknown")}
        self.fix_summary.setText(f"{len(fx)} fixes apply to this computer: {counts['applied']} in place, "
                                 f"{counts['available']} available, {counts['conflict'] + counts['unknown']} need a look.")
        self._fill(self.fix_rows, [(f["title"], {"applied": "In place", "available": "Not applied",
                                                  "conflict": "Conflicts with another", "unknown": "Couldn't check"
                                                  }.get(f["status"], f["status"])) for f in fx if f["status"] != "not-needed"])
        mods = d.get("modules") or []
        if mods:
            self.fix_card.add(label("Kernel modules built by this app: " + "; ".join(mods), "muted"))

    @staticmethod
    def _qt() -> str:
        from PyQt6.QtCore import QT_VERSION_STR
        return QT_VERSION_STR

    def _got_software(self, d: dict):
        dev = (self.win.state or {}).get("device", {})
        dist_ = d.get("distro", {})
        sysd = d.get("system", {})
        self._fill(self.sys_rows, [("Model", dev.get("model", "")), ("Running kernel", sysd.get("kernel", "")),
                                   ("Surface kernel", "yes" if sysd.get("surface_kernel") else "no"),
                                   ("System", dist_.get("name") or dist_.get("id", "")),
                                   ("Secure Boot", sysd.get("secure_boot", ""))])
        self._fill(self.parts_rows, [(c["title"], c["installed"] or "Not installed") for c in d.get("components", [])
                                     if c["installable"] or c["installed"]])
        self.info["components"] = [(c["title"], c["installed"]) for c in d.get("components", []) if c["installed"]]
        self.info["system"] = sysd

    def copy_info(self):
        from PyQt6.QtWidgets import QApplication
        QApplication.clipboard().setText(errorlog.scrub(self.version_text()))
        self.win.toast("Version info copied.")

    def version_text(self) -> str:
        i = self.info
        dev = (self.win.state or {}).get("device", {})
        lines = [f"Surface Companion {i.get('app', '')} (service {i.get('daemon_version', '?')})",
                 f"Model: {dev.get('model', '?')}", f"Kernel: {(i.get('system') or {}).get('kernel', '?')}",
                 f"Python {i.get('python', '?')}, Qt {self._qt()}"]
        lines += [f"{t}: {v}" for t, v in i.get("components", [])]
        for f in i.get("fixes", []):
            lines.append(f"fix {f['id']}: {f['status']}" + (f" ({f['note']})" if f.get("note") else ""))
        sl = i.get("sleep") or {}
        if sl:
            lines.append(f"sleep: lockdown {sl.get('lockdown') or '?'}; states {sl.get('state') or '?'}; "
                         f"mem_sleep {sl.get('mem_sleep') or '?'}; disk {sl.get('disk') or '?'}; "
                         f"{sl.get('resume') or 'no resume= argument'}")
            if sl.get("previous_boot"):
                lines.append("last sleep-related kernel lines of the previous start-up:")
                lines += ["  " + ln for ln in sl["previous_boot"]]
        return "\n".join(lines) + "\n"

    def _all_errors(self, done):
        """Entries from this window and from the background service, oldest first, passed to `done`."""
        mine = [dict(e, source=e.get("source", "?")) for e in errorlog.entries()]

        def got(theirs):
            done(sorted(mine + [e for e in (theirs or []) if isinstance(e, dict) and "t" in e], key=lambda e: e["t"]))
        self.b.call("get_errors", ok=got, err=lambda m: got([]))

    def refresh_bug_status(self):
        def show(items):
            s = errorlog.summary(items)
            self.bug_status.setText("No errors recorded." if not s["count"] else
                                    f"{s['count']} recorded ({s['errors']} errors, {s['count'] - s['errors']} handled "
                                    f"problems). The latest was {time.strftime('%d %b %H:%M', time.localtime(s['last']))}.")
        self._all_errors(show)

    def bug_view(self):
        self._all_errors(lambda items: ChangelogDialog(self, "Bug log", lambda: errorlog.render(items)).exec())

    def bug_copy(self):
        from PyQt6.QtWidgets import QApplication
        self._all_errors(lambda items: (QApplication.clipboard().setText(self._report(items)),
                                        self.win.toast("Report copied.")))

    def _report(self, items) -> str:
        return errorlog.scrub(self.version_text()) + "\n" + errorlog.render(items)

    def bug_save(self):
        def save(items):
            name, _ = QFileDialog.getSaveFileName(self, "Save report", str(Path.home() / "surface-companion-report.txt"),
                                                  "Text (*.txt)")
            if name:
                Path(name).write_text(self._report(items))
                self.win.toast(f"Saved {name}")
        self._all_errors(save)

    def bug_clear(self):
        if confirm(self, "Clear the bug log?", "All recorded errors are deleted. You will be asked for your password.",
                   "", "Clear", danger=True):
            errorlog.clear()
            self.b.call("clear_errors", ok=lambda _: self.refresh_bug_status(), err=lambda m: self.refresh_bug_status())
