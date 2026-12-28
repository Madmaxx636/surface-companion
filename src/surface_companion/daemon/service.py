"""D-Bus front end for the privileged daemon (Gio only, no extra dependencies).

Bus name:  org.surfacecompanion.Daemon
Object:    /org/surfacecompanion/Daemon
Interface: org.surfacecompanion.Daemon1
  Call(action, json_args) -> json_result
  signals: JobOutput(job, line), JobFinished(job, ok, message), StateChanged()
Authorisation is checked per call through polkit.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import traceback
import uuid

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from .. import actionlog, errorlog, __version__, actions, sysfs  # noqa: E402
from ..hw import sleeptest, throttle, unplug  # noqa: E402
from ..fixes.base import WAITING_PREFIX, WaitingForUser  # noqa: E402

NAME = "org.surfacecompanion.Daemon"
PATH = "/org/surfacecompanion/Daemon"
IFACE = "org.surfacecompanion.Daemon1"
BOOT_DELAY = 60
DAILY = 24 * 3600
XML = f"""
<node>
  <interface name="{IFACE}">
    <method name="Call">
      <arg type="s" name="action" direction="in"/>
      <arg type="s" name="args" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <signal name="JobOutput"><arg type="s" name="job"/><arg type="s" name="line"/></signal>
    <signal name="JobFinished"><arg type="s" name="job"/><arg type="b" name="ok"/><arg type="s" name="message"/></signal>
    <property name="Version" type="s" access="read"/>
  </interface>
</node>
"""


class Daemon:
    def __init__(self, bus_type, insecure: bool):
        self.bus_type = bus_type
        self.insecure = insecure
        self.settings = actions.Settings()
        self.actions = actions.build(self.settings)
        self.job_lock = threading.Lock()
        self.conn: Gio.DBusConnection | None = None
        self.loop = GLib.MainLoop()

    # -- polkit
    def authorised(self, sender: str, polkit_id: str) -> bool:
        if not polkit_id or self.insecure:
            return True
        proxy = Gio.DBusProxy.new_sync(
            self.conn, Gio.DBusProxyFlags.NONE, None, "org.freedesktop.PolicyKit1",
            "/org/freedesktop/PolicyKit1/Authority", "org.freedesktop.PolicyKit1.Authority", None)
        subject = ("system-bus-name", {"name": GLib.Variant("s", sender)})
        res = proxy.call_sync(
            "CheckAuthorization",
            GLib.Variant("((sa{sv})sa{ss}us)", (subject, polkit_id, {}, 1, "")),   # 1 = allow user interaction
            Gio.DBusCallFlags.NONE, 120_000, None)
        return bool(res.unpack()[0][0])

    def caller_uid(self, sender: str) -> int:
        return self.conn.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetConnectionUnixUser",
            GLib.Variant("(s)", (sender,)), None, Gio.DBusCallFlags.NONE, 10_000, None).unpack()[0]

    # -- dispatch
    def on_call(self, conn, sender, path, iface, method, params, invocation):
        if method != "Call":
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
            return
        action, raw = params.unpack()
        threading.Thread(target=self._handle, args=(sender, action, raw, invocation), daemon=True).start()

    def _handle(self, sender, name, raw, invocation):
        try:
            act = self.actions.get(name)
            if act is None:
                raise ValueError(f"Unknown action: {name}")
            args = json.loads(raw) if raw else {}
            if name.endswith("_password_prompts"):
                args["_uid"] = self.caller_uid(sender)       # overrides anything the caller sent
            if not self.authorised(sender, act.polkit):
                invocation.return_dbus_error("org.surfacecompanion.Error.NotAuthorized", "Not authorised")
                return
            if act.polkit:                        # everything that changes something goes in the record
                actionlog.record(f"asked: {name} {json.dumps({k: v for k, v in args.items() if k != '_uid'})}")
            if act.job:
                job = uuid.uuid4().hex[:8]
                threading.Thread(target=self._run_job, args=(job, act, args), daemon=True).start()
                invocation.return_value(GLib.Variant("(s)", (json.dumps({"job": job}),)))
            else:
                result = act.fn(args)
                invocation.return_value(GLib.Variant("(s)", (json.dumps(result),)))
        except Exception as e:  # noqa: BLE001 - always answer the caller
            if not isinstance(e, (ValueError, RuntimeError, KeyError, PermissionError)):
                sys.stderr.write(traceback.format_exc())   # unexpected: keep the details for bug reports
                errorlog.record(f"daemon: {name}", exc=e)
            else:
                sys.stderr.write(f"{name}: {e}\n")
                if not isinstance(e, PermissionError):
                    errorlog.record(f"daemon: {name}", exc=e, level="warning")
            invocation.return_dbus_error("org.surfacecompanion.Error.Failed", str(e) or e.__class__.__name__)

    def _emit(self, signal: str, fmt: str, values: tuple):
        self.conn.emit_signal(None, PATH, IFACE, signal, GLib.Variant(fmt, values))

    def _run_job(self, job: str, act, args: dict):
        if not self.job_lock.acquire(blocking=False):
            self._emit("JobFinished", "(sbs)", (job, False, "Another change is already in progress"))
            return
        def out(line: str) -> None:
            actionlog.record(line)
            self._emit("JobOutput", "(ss)", (job, line))
        try:
            msg = act.fn(args, out)
            actionlog.record(f"finished: {msg if isinstance(msg, str) else 'ok'}")
            self._emit("JobFinished", "(sbs)", (job, True, msg if isinstance(msg, str) else json.dumps(msg)))
        except WaitingForUser as e:                          # not a failure: something for the person to do first
            actionlog.record(f"waiting: {e}")
            self._emit("JobFinished", "(sbs)", (job, False, WAITING_PREFIX + str(e)))
        except Exception as e:  # noqa: BLE001
            actionlog.record(f"failed: {e}")
            errorlog.record("daemon: job", exc=e, level="warning" if isinstance(e, (ValueError, RuntimeError)) else "error")
            self._emit("JobFinished", "(sbs)", (job, False, str(e) or e.__class__.__name__))
        finally:
            self.job_lock.release()

    def _hold_thermal_limits(self):
        """Every 10 seconds: thermald, firmware or a resume may have put other limits back, or the charger moved."""
        self._ticks = getattr(self, "_ticks", 0) + 1
        if self._ticks % 2 == 0:
            try:
                throttle.hold_temperature()
                source = throttle.current_source()
                if source != getattr(self, "_source", source):     # plugged in, unplugged, or folded into a tablet
                    throttle.apply()
                self._source = source
            except Exception as e:  # noqa: BLE001 - never take the service down
                sys.stderr.write(f"temperature hold: {e}\n")
                errorlog.record("daemon: temperature hold", exc=e, level="warning")
        if self._ticks % 10 == 1:
            try:
                throttle.apply()
            except Exception as e:  # noqa: BLE001 - never take the service down
                sys.stderr.write(f"thermal limits: {e}\n")
                errorlog.record("daemon: thermal limits", exc=e, level="warning")

    def _tick(self):
        self._hold_thermal_limits()
        self.settings.tick_all()          # automatic profile and keyboard backlight timeout; no-ops unless enabled
        try:
            self.settings.ram.tick()      # keeps memory free: here only, so nothing but the service ever does it
        except Exception as e:  # noqa: BLE001 - never take the service down
            errorlog.record("daemon: memory", exc=e, level="warning")
        if self._ticks % 5 == 0:
            self._mind_gpu()
        return True

    def _mind_gpu(self):
        """A Surface Book's GPU taken off the bus for a detach that then did not happen is brought back."""
        busy = getattr(self, "_gpu_thread", None)
        if unplug.released() is None or (busy and busy.is_alive()):
            return

        def go():
            try:
                res = unplug.recover()
                if res["result"] != "detaching":
                    actionlog.record(f"GPU brought back: {res['result']}: {res['message'].splitlines()[0]}")
            except Exception as e:  # noqa: BLE001 - never take the service down
                errorlog.record("daemon: the GPU", exc=e, level="warning")
        self._gpu_thread = threading.Thread(target=go, daemon=True)
        self._gpu_thread.start()

    def _autofix(self, reason: str) -> bool:
        """Run the background fix job in a thread so the bus stays responsive. Returns True (keep the timer)."""
        def go():
            try:
                actions.run_background(self.settings, reason)
            except Exception as e:  # noqa: BLE001 - never take the service down
                sys.stderr.write(traceback.format_exc())
                errorlog.record("daemon: automatic fixes", exc=e)
        threading.Thread(target=go, daemon=True).start()
        return True

    # -- sleep/resume: firmware often resets performance mode, so put saved settings back
    def on_login1(self, conn, sender, path, iface, signal, params):
        if signal == "PrepareForSleep" and not params.unpack()[0]:
            # a sleep test is judged here, not only when a window asks: a later restart must not look like a failed wake
            GLib.timeout_add_seconds(8, lambda: sleeptest.result() and False)
            sysfs.run(["systemctl", "start", "--no-block", "surface-companion-update.service"], timeout=20)
            errs = self.settings.reapply()
            if errs:
                sys.stderr.write("reapply after resume: " + "; ".join(errs) + "\n")
                errorlog.record("daemon: reapply after resume", "; ".join(errs), level="warning")

    def run(self):
        info = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]

        def bus_acquired(conn, name):
            self.conn = conn
            conn.register_object(PATH, info, self.on_call, lambda *a: GLib.Variant("s", __version__), None)
            if self.bus_type == Gio.BusType.SYSTEM:
                conn.signal_subscribe("org.freedesktop.login1", "org.freedesktop.login1.Manager", "PrepareForSleep",
                                      "/org/freedesktop/login1", None, Gio.DBusSignalFlags.NONE, self.on_login1)

        def name_acquired(conn, name):
            for e in self.settings.reapply():
                sys.stderr.write(f"reapply at start: {e}\n")
                errorlog.record("daemon: reapply at start", str(e), level="warning")
            self.settings.kbd.start_if_configured()
            GLib.timeout_add_seconds(1, self._tick)
            # Automatic fixes: a minute after start (boot or install), then once a day.
            GLib.timeout_add_seconds(BOOT_DELAY, lambda: self._autofix("start") and False)
            GLib.timeout_add_seconds(DAILY, lambda: self._autofix("daily"))

        def name_lost(conn, name):
            sys.stderr.write(f"Could not own {name}\n")
            self.loop.quit()

        Gio.bus_own_name(self.bus_type, NAME, Gio.BusNameOwnerFlags.NONE, bus_acquired, name_acquired, name_lost)
        self.loop.run()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="surface-companiond")
    ap.add_argument("--version", action="version", version=f"surface-companiond {__version__}")
    ap.add_argument("--session", action="store_true", help="use the session bus (development)")
    ap.add_argument("--insecure-no-auth", action="store_true", help="skip polkit (development only)")
    ap.add_argument("--dgpu-users", action="store_true",
                    help="print programs that have the discrete GPU open; exit 1 if there are any (used by the detach handler)")
    ap.add_argument("--notify-detach-refused", metavar="PROGRAMS",
                    help="tell the logged-in user why the screen stayed locked (used by the detach handler)")
    ap.add_argument("--dgpu-release", action="store_true",
                    help="take the discrete GPU off the bus before the screen comes off; exit 1 to keep the screen "
                         "locked (used by the detach handler)")
    ap.add_argument("--dgpu-restore", action="store_true",
                    help="bring the discrete GPU back (used by the attach and detach-abort handlers)")
    ap.add_argument("--diag", nargs="?", const="-", metavar="FILE",
                    help="run every check and write one text report (to FILE, or the screen); needs administrator rights")
    ap.add_argument("--repair", action="store_true",
                    help="apply and repair fixes once, then exit (run by surface-companion-repair.service after updates)")
    ap.add_argument("--watch", action="store_true",
                    help="warn when the NVIDIA GPU disconnects (run by surface-companion-watch.service)")
    ap.add_argument("--update", action="store_true",
                    help="install updates once if turned on, then exit (run by surface-companion-update.service)")
    ap.add_argument("--update-app", action="store_true",
                    help="install the newest Surface Companion release now, whatever the automatic-update setting")
    a = ap.parse_args(argv)
    errorlog.install_hooks("daemon")
    if a.update_app:
        from .. import updates
        from ..fixes import auto
        from ..pkg import distro
        auto.wait_for_package_manager()
        try:
            updates.update_app(distro.detect().family, lambda line: print(line, flush=True))
        except Exception as e:  # noqa: BLE001
            errorlog.record("updates: app", exc=e, level="warning")
            print(f"update failed: {e}", flush=True)
            return 1
        return 0
    if a.watch:
        from .. import watcher
        return watcher.run()
    if a.update:
        from .. import updates
        from ..fixes import auto
        if updates.load()["enabled"] and auto.wait_for_package_manager():
            updates.run(lambda line: print(line, flush=True))
        return 0
    if a.diag:
        from .. import diag, fixes
        text = diag.collect(actions.get_device(), actions.get_distro(), fixes_rows=fixes.evaluate(actions._ctx()))
        if a.diag == "-":
            print(text)
        else:
            print(diag.write(a.diag, text))
        return 0
    if a.dgpu_users:
        from ..hw import book
        users = book.dgpu_users()
        print(", ".join(f"{u['comm']} (pid {u['pid']})" for u in users[:8]) + (" and more" if len(users) > 8 else ""))
        sys.exit(1 if users else 0)
    if a.dgpu_release or a.dgpu_restore:
        from .. import watcher
        return watcher.release_gpu() if a.dgpu_release else watcher.restore_gpu()
    if a.notify_detach_refused is not None:
        from .. import watcher
        watcher.detach_refused(a.notify_detach_refused)
        return 0
    if a.repair:
        actions.run_background(actions.Settings(), "after update", lambda line: print(line, flush=True))
        return
    if a.insecure_no_auth and not a.session:
        sys.exit("--insecure-no-auth is only allowed together with --session")
    Daemon(Gio.BusType.SESSION if a.session else Gio.BusType.SYSTEM, a.insecure_no_auth).run()


if __name__ == "__main__":
    sys.exit(main())
