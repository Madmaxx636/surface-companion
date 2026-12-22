"""The Windows-parity checklist: what a Surface does under Windows, and whether it does the same here.

Every item names what Windows does, the automatic checks (from `systemtest`) that bear on it, and optionally a
question only a person can answer ("did the screen come back after sleep?"). Scoring combines the two, so the
result says plainly what works, what does not, and what has not been tried yet. The list is also the to-do list
for the project: an item that fails on a model is a bug to fix for that model.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .device import Device

PASS, WARN, FAIL, UNTESTED, NA = "pass", "warn", "fail", "untested", "n/a"


@dataclass(frozen=True)
class Item:
    id: str
    area: str
    title: str
    windows: str                                  # what the person gets under Windows
    checks: tuple[str, ...] = ()                  # systemtest check ids that bear on it
    ask: str = ""                                 # a yes/no question for a person; "" when checks alone decide
    applies: Callable[[Device], bool] = field(default=lambda d: True)


def _book(d: Device) -> bool:
    return d.family == "book"


def _has_cam(d: Device) -> bool:
    return d.family != "hub"


ITEMS: list[Item] = [
    Item("boot", "Start-up", "Boots straight to the desktop with Secure Boot on",
         "Secure Boot is on and nothing asks for keys or passwords at start-up.", ("kernel", "secureboot")),
    Item("keyboard", "Input", "Keyboard works everywhere, including the login screen",
         "The keyboard works from power-on.", ("sam", "input"), "Does the keyboard type correctly at the login screen?"),
    Item("touchpad", "Input", "Every touchpad press registers on the first click",
         "A press clicks once; taps and two-finger scroll work.", ("input",),
         "Does every press of the touchpad click on the first try?"),
    Item("touch", "Input", "Touchscreen and pen", "Touch, multi-touch and the pen work and do not ghost.", ("touch",),
         "Do touch and the pen respond correctly?", lambda d: d.family != "hub" and d.family != "studio"),
    Item("brightness", "Display", "Brightness keys and automatic dimming",
         "Brightness changes smoothly and remembers its level.", ("display",), "Do the brightness keys change the screen?"),
    Item("rotate", "Display", "Screen rotates in tablet use",
         "The picture follows the screen when it is turned.", ("sensors",), "Does the picture rotate when you turn the screen?",
         lambda d: d.family in ("pro", "go", "book", "laptop-studio", "surface3")),
    Item("battery", "Power", "Battery level, charging and charge limit",
         "Percentage is right, charging is steady, and a charge limit is offered.", ("battery",)),
    Item("perf", "Power", "Performance modes", "Best power efficiency, Balanced and Best performance work.", ("perf",)),
    Item("thermal", "Power", "Stays cool and quiet without throttling",
         "No sudden slowdowns or hot spots in normal use.", ("thermal",)),
    Item("sleep", "Sleep", "Sleep: lid close or power key, then wakes to the desktop",
         "Closing the lid sleeps; opening it wakes in a few seconds with the session intact.", ("sleep",),
         "Does it wake to your desktop every time after sleeping?"),
    Item("hibernate", "Sleep", "Hibernate resumes the session",
         "Hibernate saves everything and resumes it.", (), "Does hibernate bring your session back?"),
    Item("wifi", "Connectivity", "Wi-Fi and Bluetooth", "Both connect fast, stay connected and survive sleep.", ("wifi",),
         "Do Wi-Fi and Bluetooth reconnect on their own after sleep?"),
    Item("camera", "Cameras", "Front and rear cameras work in common apps",
         "Video calls and photos work in any app.", ("camera",), "Does a camera work in a video call app?", _has_cam),
    Item("audio", "Sound", "Speakers, microphone and headphone jack",
         "Sound plays, the microphone records, and plugging in headphones switches output.", (),
         "Do the speakers, the microphone and the headphone jack all work?"),
    Item("detach", "Surface Book", "Detaching the screen is one press and a few seconds",
         "The latch releases without closing programs, and the screen carries on.", ("dtx",),
         "Does the screen release when you press detach?", _book),
    Item("attach", "Surface Book", "Re-attaching brings back the keyboard and the NVIDIA GPU",
         "Everything is back within a few seconds.", ("dgpu",), "After re-attaching, is the keyboard back and does the GPU appear?", _book),
    Item("gpu", "Graphics", "The graphics chip is used when it should be",
         "Games use the fast GPU; everything else saves power.", ("dgpu",), "", lambda d: d.family in ("book", "laptop-studio")),
    Item("firmware", "Drivers", "No missing firmware or driver errors", "Nothing in the system log complains about hardware.",
         ("firmware", "kerrors")),
    Item("updates", "Updates", "Updates arrive on their own and nothing breaks them",
         "Drivers and fixes install automatically.", ("repo", "services", "disk")),
]


def applicable(dev: Device) -> list[Item]:
    return [i for i in ITEMS if i.applies(dev)]


def _worst(statuses: list[str]) -> str:
    order = {"fail": 3, "warn": 2, "skip": 0, "ok": 1}
    return max(statuses, key=lambda s: order.get(s, 0)) if statuses else "skip"


def score_item(item: Item, results: dict[str, dict], answers: dict[str, bool]) -> dict:
    """{"id","status","why"}: the automatic checks and the person's answer, combined. A "no" answer fails the item
    whatever the checks say; a "yes" cannot hide a failed check."""
    got = [results[c]["status"] for c in item.checks if c in results]
    auto = _worst(got) if got else None
    said = answers.get(item.id)
    why = []
    if said is False:
        return {"id": item.id, "status": FAIL, "why": "You said it does not work."}
    if auto == "fail":
        return {"id": item.id, "status": FAIL, "why": "; ".join(results[c]["detail"] for c in item.checks
                                                                   if c in results and results[c]["status"] == "fail")}
    if auto == "warn":
        why = [results[c]["detail"] for c in item.checks if c in results and results[c]["status"] == "warn"]
        return {"id": item.id, "status": WARN, "why": "; ".join(why)}
    if item.ask and said is None:
        return {"id": item.id, "status": UNTESTED, "why": "Needs a yes or no from you."}
    if said is True or auto == "ok":
        return {"id": item.id, "status": PASS, "why": ""}
    why = "Run the health check." if item.checks and not got else "No check applies on this machine."
    return {"id": item.id, "status": UNTESTED, "why": why}


def score(dev: Device, results: dict[str, dict], answers: dict[str, bool] | None = None) -> dict:
    """Scores every item that applies to this model. `percent` counts only items that were actually tried."""
    answers = answers or {}
    rows = []
    for it in applicable(dev):
        s = score_item(it, results, answers)
        rows.append({**s, "area": it.area, "title": it.title, "windows": it.windows, "ask": it.ask})
    tried = [r for r in rows if r["status"] != UNTESTED]
    good = sum(1 for r in tried if r["status"] == PASS)
    counts = {k: sum(1 for r in rows if r["status"] == k) for k in (PASS, WARN, FAIL, UNTESTED)}
    return {"rows": rows, "counts": counts, "percent": round(100 * good / len(tried)) if tried else 0}


def questions(dev: Device, results: dict[str, dict]) -> list[Item]:
    """Items that still need a person's yes or no, in checklist order (so a guided test can walk through them)."""
    return [i for i in applicable(dev) if i.ask]


def report_section(sc: dict) -> str:
    mark = {PASS: "PASS", WARN: "WARN", FAIL: "FAIL", UNTESTED: "----"}
    c = sc["counts"]
    out = [f"Windows parity: {sc['percent']}% of the items tried work "
           f"({c[PASS]} pass, {c[WARN]} warn, {c[FAIL]} fail, {c[UNTESTED]} not tried)", ""]
    area = None
    for r in sc["rows"]:
        if r["area"] != area:
            area = r["area"]
            out.append(area)
        out.append(f"  [{mark[r['status']]}] {r['title']}" + (f": {r['why']}" if r["why"] and r["status"] != PASS else ""))
    return "\n".join(out) + "\n"
