"""Tuning page: what the processor and graphics chip are doing right now, and one opt-in GPU clock offset."""
from __future__ import annotations

import os
import time
from pathlib import Path

import threading

from PyQt6.QtCore import QTimer, pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout, QLineEdit, QScrollArea, QSpinBox, QVBoxLayout,
                             QWidget)

from .. import gpuapps, recorder, steamgames, steamgs
from .pages import Page
from .dialogs import confirm
from .widgets import Card, Collapsible, Row, Toggle, button, label


class TuningPage(Page):
    steam_restarted = pyqtSignal(str)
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
        self.report.hide()
        rec.add(self.report)
        self.body.addWidget(rec)
        self.apps_card = Card("Graphics chip for each app")
        self.auto = Toggle()
        self.auto.clicked.connect(self._set_automatic)
        self.apps_card.add(Row("Choose automatically", "Games and game launchers start on NVIDIA, everything else on "
                               "Intel. It takes effect the next time an app is started.", self.auto))
        self.app_fold = Collapsible("Choose for each app")
        self.app_find = QLineEdit()
        self.app_find.setPlaceholderText("Find an app")
        self.app_find.setClearButtonEnabled(True)
        self.app_find.textChanged.connect(self._filter_apps)
        self.app_fold.body_lay.addWidget(self.app_find)
        self.app_list = QWidget()
        _l = QVBoxLayout(self.app_list)
        _l.setContentsMargins(0, 0, 8, 0)
        _l.setSpacing(0)
        self.app_scroll = QScrollArea()
        self.app_scroll.setWidgetResizable(True)
        self.app_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.app_scroll.setFixedHeight(220)             # a short window onto the list, never a page-long scroll
        self.app_scroll.setWidget(self.app_list)
        self.app_fold.body_lay.addWidget(self.app_scroll)
        self.apps_card.add(self.app_fold)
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
        if steamgs.installed() != getattr(self, "_gs_seen", None):       # gamescope was just installed (or removed)
            self._fill_steam()
        elif self.gs_card.isVisible() and self.gs_restart.isEnabled():
            self.gs_restart.setVisible(self._restart_needed())              # Steam was opened or closed meanwhile
        self.b.call("get_tuning", ok=self.show_reading, err=lambda m: None)

    def _set(self, mhz: int):
        self.act("set_gpu_offset", {"offset": mhz}, ok=lambda _: self._poll())

    def _set_cores(self, count: int, smt: bool):
        self._cores_seen = None
        self.act("set_cpu_cores", {"cores": count, "smt": smt}, ok=lambda _: self._poll())

    def _build_steam(self):
        self.gs_card = Card("Steam with upscaling (gamescope)")
        self.gs_card.add(label(
            "gamescope is a small window that sits between a game and the screen. The window is always the screen's "
            "own resolution, but the game draws at a smaller size and gamescope stretches the picture up to fit. "
            "Drawing fewer pixels is faster and cooler; the scaler then makes the picture sharp again.", "muted"))
        self.gs_card.add(label(
            "Each game: Steam itself stays a normal window. Every installed game gets the launch option "
            "\"surface-companion-game %command%\", so it opens inside gamescope when you press Play. Games whose "
            "launch options you wrote yourself are not touched; clear the option on one game to leave it out. Changes "
            "you make below, including switching this off, apply to the next game you start; Steam does not need "
            "restarting. Only the one-time setup of the launch options waits for Steam to be closed (a game installed "
            "while Steam is open is set up the next time Steam is closed).", "muted"))
        self.gs_card.add(label(
            "The screen never changes mode: a game that asks for a lower resolution only changes the size gamescope "
            "draws at, so the panel is not asked to scale anything.", "muted"))
        self.gs_card.add(label(
            "While playing: Super+F toggles fullscreen, Super+U switches FSR on and off, Super+Y switches NIS on and "
            "off, Super+N switches to sharp pixels, Super+I and Super+O raise and lower the sharpness, Super+S takes "
            "a screenshot, Super+G grabs the keyboard.", "muted"))
        self.gs_status = label("", "muted")
        self.gs_install = button("Install gamescope", "primary",
                                 lambda: self.act("apply_fix", {"id": "gamescope-install"},
                                                  ok=lambda _: self._fill_steam()))
        self.gs_on = Toggle()
        self.gs_on.clicked.connect(lambda: self._steam_set(enabled=self.gs_on.isChecked()))
        self.gs_auto = Toggle()
        self.gs_auto.clicked.connect(lambda: self._steam_set(auto=self.gs_auto.isChecked()))
        self.gs_scale = self._steam_combo(steamgs.SCALE_LABELS, "scale")
        self.gs_filter = self._steam_combo(steamgs.FILTERS, "filter")
        self.gs_mode = self._steam_combo(steamgs.MODES, "mode")
        self.gs_scope = self._steam_combo(steamgs.SCOPES, "scope")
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
        self.gs_restart = button("Restart Steam to finish setup", "primary", self._restart_steam)
        self.gs_restart.hide()
        self.steam_restarted.connect(self._steam_restarted)
        self.gs_card.add(self.gs_restart)
        self.gs_card.add(Row("Run Steam in gamescope", "Turns the whole thing on or off. When on, Steam's menu entry starts Steam inside gamescope, and every game started from Steam gets the settings below. Off puts the menu entry back.",
                             self.gs_on))
        self.gs_card.add(Row("Pick the best settings for this computer",
                             "Looks at the graphics chip and the screen and chooses the game resolution and scaler, "
                             "the way the Steam Deck is tuned for its screen. This is upscaling only (FSR); it does "
                             "not make extra frames. Switch it off to choose yourself.", self.gs_auto))
        self.gs_card.add(Row("Game resolution", "The size games draw at, as a share of the screen's width and height. Smaller is faster but softer. Quality (67%) suits most games; Performance (50%) is for the heaviest. Low (42%), Ultra performance (33%) and Minimum (25%) are for weak graphics chips and very heavy games, and look soft and blocky. Native draws at full size and does no upscaling.",
                             self.gs_scale))
        self.gs_card.add(Row("Scaler", "How the smaller picture is stretched up. FSR (AMD) works on any chip and is the usual choice. NIS is NVIDIA's version and is a little softer. Smooth blurs the picture; Sharp pixels keeps hard edges and suits pixel-art games.", self.gs_filter))
        self.gs_card.add(Row("Sharpness", "How much edge detail FSR and NIS add back after scaling. 0 is softest, 20 is sharpest; too high looks harsh. Does nothing for the Smooth and Sharp pixels scalers.", self.gs_sharp))
        self.gs_card.add(Row("Frame rate limit", "Stops games drawing faster than this. A cap that matches what the game can reach gives steadier motion, less heat and less fan noise. No limit gives the highest speed.",
                             self.gs_fps))
        self.gs_card.add(Row("Performance overlay", "Shows frame rate, temperatures and load on screen while playing. It needs MangoHud installed; without it this does nothing.",
                             self.gs_overlay))
        self.gs_card.add(Row("Start games in gamescope", "Each game: Steam stays a normal window and every game "
                             "opens in gamescope. The whole Steam window: Steam itself runs inside gamescope, full "
                             "screen, with no minimise or resize; every game then inherits it.", self.gs_scope))
        self.gs_mode_row = Row("Steam window", "Big Picture is Steam's full-screen, controller-friendly mode and stays readable at a lower game resolution. A normal Steam window is drawn at the game resolution too, so text looks soft.", self.gs_mode)
        self.gs_card.add(self.gs_mode_row)
        self.gs_card.hide()
        self.body.addWidget(self.gs_card)

    def _steam_combo(self, options: dict, key: str) -> QComboBox:
        box = QComboBox()
        for name, text in options.items():
            box.addItem(text, name)
        box.activated.connect(lambda i, k=key, b=box: self._steam_set(**{k: b.itemData(i)}))
        return box

    def _restart_needed(self) -> bool:
        cfg = steamgs.settings()
        return bool(cfg["scope"] == "games" and steamgames.steam_running() and steamgames.pending(cfg["enabled"]))

    def _restart_steam(self):
        if steamgames.game_running():
            self.win.toast("A game is running. Quit it first; closing Steam would stop it.")
            return
        if not confirm(self, "Restart Steam?", "Steam closes and opens again so the games can be set up for gamescope.",
                       "Downloads and updates in Steam pause while it is closed. Nothing else is changed.", "Restart Steam"):
            return
        self.gs_restart.setEnabled(False)
        self.gs_restart.setText("Restarting Steam…")
        enabled = steamgs.settings()["enabled"]

        def work():
            try:
                msg = steamgames.restart_steam(enabled)
            except Exception as e:  # noqa: BLE001 - shown as a message, never a crash
                msg = f"Couldn't restart Steam: {e}"
            self.steam_restarted.emit(msg)
        threading.Thread(target=work, daemon=True).start()

    def _steam_restarted(self, msg: str):
        self.gs_restart.setEnabled(True)
        self.gs_restart.setText("Restart Steam to finish setup")
        self.win.toast(msg)
        self._fill_steam()

    def _steam_set(self, **changes):
        try:
            steamgs.configure(**changes)
            if steamgs.last_note:
                self.win.toast(steamgs.last_note)
        except Exception as e:                   # a bad file or folder must show as a message, never close the window
            self.win.toast(f"Couldn't save that: {e}")
        self._fill_steam()

    def _fill_steam(self):
        self.gs_card.setVisible(steamgs.steam_installed())
        cfg = steamgs.settings()
        have = steamgs.installed()
        self.gs_install.setVisible(not have)
        self.gs_on.setEnabled(have)
        self.gs_status.setText("" if have else "gamescope wasn't found (looked on the PATH, in /usr/games, "
                               "/usr/local/bin and ~/.local/bin). Install it, and this page notices by itself.")
        self._gs_seen = have
        self.gs_restart.setVisible(have and self._restart_needed())
        self.gs_on.set_silently(cfg["enabled"])
        self.gs_auto.set_silently(cfg["auto"])
        for w in (self.gs_scale, self.gs_filter, self.gs_sharp):
            w.setEnabled(not cfg["auto"])
        self.gs_mode_row.setVisible(cfg["scope"] == "steam")
        for box, key in ((self.gs_scale, "scale"), (self.gs_filter, "filter"), (self.gs_mode, "mode"),
                         (self.gs_scope, "scope")):
            box.setCurrentIndex(max(0, box.findData(cfg[key])))
        self.gs_fps.setCurrentIndex(steamgs.FPS_CAPS.index(cfg["fps_limit"]))
        self.gs_sharp.setValue(cfg["sharpness"])
        self.gs_overlay.set_silently(cfg["overlay"])
        native = steamgs.native_size()
        crashed = steamgs.last_failure()
        if crashed:
            self.gs_status.setText(crashed + " Its full details are in "
                                   "~/.local/state/surface-companion/gamescope-failure.txt.")
        elif have and native and cfg["auto"]:
            self.gs_status.setText(steamgs.describe_auto(native) + " Switch the automatic setting off to choose "
                                   "the resolution and scaler yourself.")
        elif have and native and cfg["scale"] != "native":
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
            w = lay.takeAt(0).widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        apps = gpuapps.apps()
        for app in apps:
            pick = QComboBox()
            pick.addItems(["Intel", "NVIDIA"])
            pick.setCurrentIndex(app["gpu"] == "nvidia")
            pick.setEnabled(not app["yours"])
            pick.activated.connect(lambda i, a=app["id"]: self._pick_app(a, "nvidia" if i else "intel"))
            row = Row(app["name"], "You have your own menu entry for this one." if app["yours"] else "", pick)
            row.setProperty("appname", app["name"].lower())
            lay.addWidget(row)
        lay.addStretch(1)
        self._summarize_apps(apps)
        self._filter_apps(self.app_find.text())

    def _summarize_apps(self, apps=None):
        apps = gpuapps.apps() if apps is None else apps
        n = sum(1 for a in apps if a["gpu"] == "nvidia")
        self.app_fold.set_summary(f"Choose for each app ({n} on NVIDIA, {len(apps) - n} on Intel)")

    def _pick_app(self, app_id: str, gpu: str):
        gpuapps.choose(app_id, gpu)
        self._summarize_apps()

    def _filter_apps(self, text: str):
        text = text.strip().lower()
        for i in range(self.app_list.layout().count()):
            w = self.app_list.layout().itemAt(i).widget()
            if w is not None:
                w.setVisible(not text or text in (w.property("appname") or ""))

    def _set_automatic(self):
        gpuapps.set_automatic(self.auto.isChecked())

    def _toggle_recording(self):
        if self.samples is None:
            self.samples = []
            self.report.setText("Recording…")
            self.report.show()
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
        self.report.show()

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
