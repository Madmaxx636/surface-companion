"""Tuning page: what the processor and graphics chip are doing right now, and one opt-in GPU clock offset."""
from __future__ import annotations

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QHBoxLayout, QSpinBox

from .pages import Page
from .widgets import Card, Row, button, label


class TuningPage(Page):
    key, title = "tuning", "Tuning"
    subtitle = "Live readings, and one graphics clock setting for those who want it."

    def build(self):
        cpu = Card("Processor")
        self.cores, self.limits, self.profile = label("—"), label("—"), label("—")
        cpu.add(Row("Speed of each core (MHz)", "", self.cores))
        cpu.add(Row("Power limits", "PL1 is sustained, PL2 is short bursts.", self.limits))
        cpu.add(Row("Performance mode", "", self.profile))
        self.body.addWidget(cpu)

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
        self._poll()
        self.timer.start()

    def _poll(self):
        if not self.isVisible():
            self.timer.stop()
            return
        self.b.call("get_tuning", ok=self.show_reading, err=lambda m: None)

    def _set(self, mhz: int):
        self.act("set_gpu_offset", {"offset": mhz}, ok=lambda _: self._poll())

    def show_reading(self, r: dict):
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
        self.off_card.setVisible(bool(off.get("supported")))
        if off.get("supported") and not self.offset.hasFocus():
            self.offset.setRange(off["min"], off["max"])
            self.offset.setSingleStep(off["step"])
            self.offset.setValue(off["offset"])
