"""Surface Companion from the command line. The desktop widget uses it too.

    surface-companion-ctl state            JSON of what the widget shows
    surface-companion-ctl profile ID       switch performance mode ("system" hands control back)
    surface-companion-ctl keyboard LEVEL   keyboard backlight level
    surface-companion-ctl open [PAGE]      show the window (starts the app if it isn't running)
    surface-companion-ctl detach           show the Book page and start detaching the screen
    surface-companion-ctl diag [FILE]      run every check and save one text report (default: your home folder)
    surface-companion-ctl dry-run          print what setting up would do, changing nothing

It talks to the same background service as the window, so changes ask for authorisation the same way.
"""
from __future__ import annotations

import json
import sys

from . import __version__

NAME, PATH, IFACE = "org.surfacecompanion.Daemon", "/org/surfacecompanion/Daemon", "org.surfacecompanion.Daemon1"


def call(action: str, args: dict | None = None):
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    try:
        conn = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        res = conn.call_sync(NAME, PATH, IFACE, "Call", GLib.Variant("(ss)", (action, json.dumps(args or {}))),
                             GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 180_000, None)
    except GLib.Error as e:
        if "ServiceUnknown" in str(e) or "NameHasNoOwner" in str(e):
            raise RuntimeError("The Surface Companion background service is not running.") from e
        raise RuntimeError(e.message) from e
    return json.loads(res.unpack()[0])


APP_NAME, APP_PATH, APP_IFACE = "org.surfacecompanion.App", "/App", "org.surfacecompanion.App"


def show_app(page: str = "", detach: bool = False) -> None:
    """Ask the running window to show itself, or start it."""
    import subprocess
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    try:
        conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        conn.call_sync(APP_NAME, APP_PATH, APP_IFACE, "Show", GLib.Variant("(sb)", (page, detach)), None,
                       Gio.DBusCallFlags.NONE, 5000, None)
    except GLib.Error:
        argv = ["surface-companion"] + (["--detach"] if detach else ["--page", page] if page else [])
        subprocess.Popen(argv, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def summary(st: dict) -> dict:
    """The small part of the full state the widget draws."""
    th = st.get("thermal") or {}
    perf = st.get("performance") or {}
    ovs = st.get("overrides") or {}
    choices = ([{"id": "system", "label": "System"}] + perf.get("choices", [])) if perf.get("available") else []
    current = None
    if choices and not ovs.get("auto_profile"):
        current = perf.get("current") if ovs.get("profile") else "system"
    kb = (st.get("display") or {}).get("keyboard")
    bk = st.get("book") or {}
    return {
        "model": (st.get("device") or {}).get("model") or "Surface",
        "temps": [{"label": t["label"], "celsius": t["celsius"], "crit": t.get("crit")} for t in th.get("temps", [])],
        "fans": [{"label": f["label"], "rpm": f["rpm"]} for f in th.get("fans", [])],
        "modes": choices, "mode": current, "auto_mode": bool(ovs.get("auto_profile")),
        "keyboard": {"value": kb.get("value") or 0, "max": kb.get("max") or 3} if kb else None,
        "book": {"dtx": bool(bk.get("dtx")), "mode": bk.get("mode")},
    }


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv in (["--help"], ["-h"], ["help"]):
        print(__doc__.strip())
        return 0
    if argv in (["--version"], ["-V"]):
        print(f"surface-companion-ctl {__version__}")
        return 0
    try:
        if argv[:1] == ["state"]:
            print(json.dumps(summary(call("get_state"))))
        elif argv[:1] == ["profile"] and len(argv) == 2:
            call("set_profile", {"profile": argv[1]})
        elif argv[:1] == ["keyboard"] and len(argv) == 2 and argv[1].isdigit():
            call("set_keyboard", {"level": int(argv[1])})
        elif argv == ["dry-run"]:
            print("\n".join(call("dry_run")))
        elif argv[:1] == ["diag"] and len(argv) <= 2:
            import os
            from pathlib import Path
            from . import device, diag
            from .hw import inputswitch
            text = call("get_diagnostics", {})
            # only this session can see KDE's switches
            text = text + "\n" + diag.section("INPUT DEVICE SWITCHES (KDE)", inputswitch.report)
            target = Path(argv[1]) if len(argv) == 2 else Path.home() / diag.default_name(device.detect())
            print(diag.write(target, text))
        elif argv[:1] == ["open"]:
            show_app(argv[1] if len(argv) > 1 else "")
        elif argv[:1] == ["detach"]:
            show_app(detach=True)
        else:
            sys.stderr.write(__doc__)
            return 2
    except RuntimeError as e:
        print(json.dumps({"error": str(e)}) if argv[:1] == ["state"] else str(e), file=sys.stderr if argv[:1] != ["state"] else sys.stdout)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
