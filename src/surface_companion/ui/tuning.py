"""Tuning page: what the processor and graphics chip are doing right now, and one opt-in GPU clock offset."""
from __future__ import annotations

import os
import time
from pathlib import Path

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QSpinBox, QVBoxLayout, QWidget

from .. import gpuapps, recorder, steamgs
from .pages import Page
from .widgets import Card, Row, Toggle, button, label


class TuningPage(Page):
    key, title = "tuning", "Cores & graphics"
    subtitle = "Which graphics chip apps use, which processor cores run, and what is happening right now."

    def build(self):
        cpu = Card("Processor")
        self.cores, self.limits, self.profile = label("—", wrap=False), label("—", wrap=False), label("—", wrap=False)
        cpu.add(Row("Speed of each core (MHz)", "", self.cores))
        cpu.add(Row("Power limits", "PL1 is sustained, PL2 is short bursts.", self.limits))
        cpu.add(Row("Performance mode", "", self.profile))
        self.load = label("—", wrap=False)
        cpu.add(Row("How busy each thread is (%)", "", self.load))
        self.body.addWidget(cpu)

        self.core_card = Card("Processor cores")
        self.core_card.add(label("Linux already spreads work over every core that is on. Turning some off saves power "
                                 "and heat; a single busy thread still only uses one.", "muted"))
        self.core_count = QSpinBox()
        self.core_count.setSuffix(" cores")
        self.smt = QCheckBox("Two threads per core")
        row = QHBoxLayout()
        row.addWidget(self.core_count)
        row.addWidget(self.smt)
        row.addWidget(button("Apply", "primary", lambda: self._set_cores(self.core_count.value(), self.smt.isChecked())))
        row.addWidget(button("All on", on_click=lambda: self._set_cores(self.core_count.maximum(), True)))
        row.addStretch(1)
        self.core_card.add_layout(row)
        self.core_card.hide()
        self.body.addWidget(self.core_card)
        self._cores_seen = None

        rec = Card("Find the cause of stutter")
        rec.add(label("Press Record, play the part that stutters for a few minutes, then come back and press Stop.",
                      "muted"))
        self.rec_button = button("Record", on_click=self._toggle_recording)
        line = QHBoxLayout()
        line.addWidget(self.rec_button)
        line.addStretch(1)
        rec.add_layout(line)
        self.report = label("")
        rec.add(self.report)
        self.body.addWidget(rec)
        self.apps_card = Card("Graphics chip for each app")
        self.auto = Toggle()
        self.auto.clicked.connect(self._set_automatic)
        self.apps_card.add(Row("Choose automatically", "Games and game launchers start on NVIDIA, everything else on "
                               "Intel. It takes effect the next time an app is started.", self.auto))
        self.app_list = QWidget()
        QVBoxLayout(self.app_list).setContentsMargins(0, 0, 0, 0)
        self.apps_card.add(self.app_list)
        self.apps_card.hide()
        self.body.addWidget(self.apps_card)

        self._build_steam()
        self.samples: list | None = None
        self.rec_timer = QTimer(self, interval=2000)
        self.rec_timer.timeout.connect(self._sample)

        self.gpu_card = Card("NVIDIA graphics")
        self.clock, self.temp, self.watts, self.why = label("—"), label("—"), label("—"), label("—")
        for title, value in (("Clock / maximum (MHz)", self.clock), ("Temperature", self.temp),
                             ("Power draw", self.watts), ("Held back by", self.why)):
            self.gpu_card.add(Row(title, "", value))
        self.body.addWidget(self.gpu_card)

        self.off_card = Card("Graphics clock offset")
        self.off_card.add(label("Nothing is changed unless you press Apply. Go up one step at a time and test with a "
                                "game: a value that is too high crashes or freezes. Reset puts the factory clocks "
                                "back.", "muted"))
        self.offset = QSpinBox()
        self.offset.setSuffix(" MHz")
        row = QHBoxLayout()
        row.addWidget(self.offset)
        row.addWidget(button("Apply", "primary", lambda: self._set(self.offset.value())))
        row.addWidget(button("Reset", on_click=lambda: self._set(0)))
        row.addStretch(1)
        self.off_card.add_layout(row)
        self.body.addWidget(self.off_card)
        self.gpu_card.hide()
        self.off_card.hide()
        self.timer = QTimer(self, interval=2000)
        self.timer.timeout.connect(self._poll)

    def on_show(self):
        self._fill_steam()
        self._fill_apps()
        self._poll()
        self.timer.start()

    def _poll(self):
        if not self.isVisible():
            self.timer.stop()
            return
        self.b.call("get_tuning", ok=self.show_reading, err=lambda m: None)

    def _set(self, mhz: int):
        self.act("set_gpu_offset", {"offset": mhz}, ok=lambda _: self._poll())

    def _set_cores(self, count: int, smt: bool):
        self._cores_seen = None
        self.act("set_cpu_cores", {"cores": count, "smt": smt}, ok=lambda _: self._poll())

    def _build_steam(self):
        self.gs_card = Card("Steam with upscaling (gamescope)")
        self.gs_card.add(label(
            "Starts Steam inside gamescope, so every game in it runs at a smaller size and is scaled up to the "
            "screen's own resolution with FSR. The screen stays on its native mode, so there is no mode switch and "
            "no scaling by the panel. Steam opens in Big Picture; Super+S toggles FSR and Super+F fullscreen while "
            "playing. It applies the next time Steam is started from the menu.", "muted"))
        self.gs_status = label("", "muted")
        self.gs_install = button("Install gamescope", "primary",
                                 lambda: self.act("apply_fix", {"id": "gamescope-install"},
                                                  ok=lambda _: self._fill_steam()))
        self.gs_on = Toggle()
        self.gs_on.clicked.connect(lambda: self._steam_set(enabled=self.gs_on.isChecked()))
        self.gs_scale = self._steam_combo(steamgs.SCALE_LABELS, "scale")
        self.gs_filter = self._steam_combo(steamgs.FILTERS, "filter")
        self.gs_mode = self._steam_combo(steamgs.MODES, "mode")
        self.gs_fps = QComboBox()
        self.gs_fps.addItems(["No limit" if v == 0 else f"{v} fps" for v in steamgs.FPS_CAPS])
        self.gs_fps.activated.connect(lambda i: self._steam_set(fps_limit=steamgs.FPS_CAPS[i]))
        self.gs_sharp = QSpinBox()
        self.gs_sharp.setRange(0, 20)
        self.gs_sharp.editingFinished.connect(lambda: self._steam_set(sharpness=self.gs_sharp.value()))
        self.gs_overlay = Toggle()
        self.gs_overlay.clicked.connect(lambda: self._steam_set(overlay=self.gs_overlay.isChecked()))
        self.gs_card.add(self.gs_status)
        self.gs_card.add(self.gs_install)
        self.gs_card.add(Row("Run Steam in gamescope", "Every game started from Steam gets the settings below.",
                             self.gs_on))
        self.gs_card.add(Row("Game resolution", "Games draw at this share of the screen and are scaled up.",
                             self.gs_scale))
        self.gs_card.add(Row("Scaler", "FSR works on any graphics chip; NIS is NVIDIA's own.", self.gs_filter))
        self.gs_card.add(Row("Sharpness", "0 is softest, 20 is sharpest. Used by FSR and NIS.", self.gs_sharp))
        self.gs_card.add(Row("Frame rate limit", "Lower heat and fan noise; leave off for the highest speed.",
                             self.gs_fps))
        self.gs_card.add(Row("Performance overlay", "Shows frame rate and temperatures (needs MangoHud).",
                             self.gs_overlay))
        self.gs_card.add(Row("Steam window", "", self.gs_mode))
        self.gs_card.hide()
        self.body.addWidget(self.gs_card)

    def _steam_combo(self, options: dict, key: str) -> QComboBox:
        box = QComboBox()
        for name, text in options.items():
            box.addItem(text, name)
        box.activated.connect(lambda i, k=key, b=box: self._steam_set(**{k: b.itemData(i)}))
        return box

    def _steam_set(self, **changes):
        try:
            steamgs.configure(**changes)
        except (OSError, ValueError) as e:
            self.win.toast(str(e))
        self._fill_steam()

    def _fill_steam(self):
        self.gs_card.setVisible(steamgs.steam_installed())
        cfg = steamgs.settings()
        have = steamgs.installed()
        self.gs_install.setVisible(not have)
        self.gs_on.setEnabled(have)
        self.gs_status.setText("" if have else "gamescope isn't installed yet.")
        self.gs_on.set_silently(cfg["enabled"])
        for box, key in ((self.gs_scale, "scale"), (self.gs_filter, "filter"), (self.gs_mode, "mode")):
            box.setCurrentIndex(max(0, box.findData(cfg[key])))
        self.gs_fps.setCurrentIndex(steamgs.FPS_CAPS.index(cfg["fps_limit"]))
        self.gs_sharp.setValue(cfg["sharpness"])
        self.gs_overlay.set_silently(cfg["overlay"])
        native = steamgs.native_size()
        if have and native and cfg["scale"] != "native":
            w, h = steamgs.render_size(native, cfg["scale"])
            self.gs_status.setText(f"Screen {native[0]}×{native[1]}; games draw at {w}×{h}.")

    def _fill_apps(self):
        gpu = ((getattr(self.win, "state", None) or {}).get("book") or {}).get("dgpu")
        self.apps_card.setVisible(bool(gpu))
        if not gpu:
            return
        self.auto.setChecked(gpuapps.settings()["automatic"])
        lay = self.app_list.layout()
        while lay.count():
            lay.takeAt(0).widget().deleteLater()
        for app in gpuapps.apps():
            pick = QComboBox()
            pick.addItems(["Intel", "NVIDIA"])
            pick.setCurrentIndex(app["gpu"] == "nvidia")
            pick.setEnabled(not app["yours"])
            pick.activated.connect(lambda i, a=app["id"]: gpuapps.choose(a, "nvidia" if i else "intel"))
            lay.addWidget(Row(app["name"], "You have your own menu entry for this one." if app["yours"] else "", pick))

    def _set_automatic(self):
        gpuapps.set_automatic(self.auto.isChecked())

    def _toggle_recording(self):
        if self.samples is None:
            self.samples = []
            self.report.setText("Recording…")
            self.rec_button.setText("Stop")
            self.rec_timer.start()
            return
        self.rec_timer.stop()
        text = "\n".join(recorder.summarize(self.samples))
        self.samples = None
        self.rec_button.setText("Record")
        try:
            folder = Path(os.path.expanduser("~/.local/state/surface-companion"))
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / time.strftime("stutter-%Y%m%d-%H%M%S.txt")
            path.write_text(text + "\n")
            text += f"\nSaved to {path}"
        except OSError:
            pass
        self.report.setText(text)

    def _sample(self):
        def got(r):
            if self.samples is not None and len(self.samples) < 3600:        # two hours is plenty
                self.samples.append(r)
        self.b.call("get_tuning", {"light": True}, ok=got, err=lambda m: None)

    def show_reading(self, r: dict):
        self.load.setText("  ".join(str(x) for x in r.get("load") or []) or "—")
        st = r.get("cores") or {}
        self.core_card.setVisible(bool(st.get("supported")))
        now = (st.get("on"), st.get("smt"), st.get("cores"))
        if st.get("supported") and now != self._cores_seen:          # don't overwrite what is being chosen
            self._cores_seen = now
            self.core_count.setRange(1, st["cores"])
            self.core_count.setValue(st["on"])
            self.smt.setChecked(st["smt"])
            self.smt.setVisible(st["smt_possible"])
        cpu = r.get("cpu") or {}
        self.cores.setText("  ".join(str(c) for c in cpu.get("cores", [])) or "—")
        rapl = r.get("rapl") or {}
        self.limits.setText(" / ".join(f"{k.upper()} {v:g} W" for k, v in rapl.items() if v is not None) or "—")
        self.profile.setText(r.get("profile") or "Not available")
        gpu = r.get("gpu") or {}
        self.gpu_card.setVisible(bool(gpu.get("present")))
        asleep = "Asleep" if gpu.get("awake") is False else "—"

        def shown(value, unit=""):
            return asleep if value is None else f"{value:g}{unit}"
        mhz, top = gpu.get("mhz"), gpu.get("max_mhz")
        self.clock.setText(f"{mhz:g} / {top:g}" if mhz is not None and top is not None else asleep)
        self.temp.setText(shown(gpu.get("temp"), " °C"))
        self.watts.setText(shown(gpu.get("watts"), " W"))
        self.why.setText(", ".join(gpu["reasons"]) or "Nothing" if "reasons" in gpu else asleep)
        off = r.get("offset") or {}
        self.off_card.setVisible(bool(off.get("supported")) and getattr(self.win, "advanced", True))
        if off.get("supported") and not self.offset.hasFocus():
            self.offset.setRange(off["min"], off["max"])
            self.offset.setSingleStep(off["step"])
            self.offset.setValue(off["offset"])
