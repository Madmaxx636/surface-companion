"""Everything the privileged daemon can be asked to do.

Pure Python with no D-Bus in it, so it can be tested against a fake sysfs tree.
Each action declares the polkit action that must be authorised before it runs.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import actionlog, automation, device, diag, fixes, powermodes, profiles, stress, sysfs, systemtest
from .fixes import auto as autofix, baseset, virtualcam
from .fixes.base import Ctx, WaitingForUser, is_managed, run_fix
from . import __version__, errorlog, kernels, passwordless, updates
from .hw import ram, throttle
from .hw import battery, book, camera, clocks, cores, display, gpu, pen, perf, sensors, sleep, sleeptest, thermal
from .hw import touchpad, unplug
from .pkg import community, distro as dist, media, nvidia, planner

POLKIT_READ = ""                                   # no authorisation needed
POLKIT_CONTROL = "org.surfacecompanion.control"
POLKIT_DETACH = "org.surfacecompanion.detach"
POLKIT_ADMIN = "org.surfacecompanion.admin"

STATE_DIR = Path(os.environ.get("SC_STATE_DIR", "/var/lib/surface-companion"))
Log = Callable[[str], None]


class Settings:
    """Values re-applied at start and after resume, because firmware tends to reset them."""
    def __init__(self, path: Path | None = None):
        self.path = path or STATE_DIR / "settings.json"
        self.unavailable: set[str] = set()     # saved settings already reported as waiting
        try:
            self.data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.data = {}
        if not isinstance(self.data, dict):            # a damaged file must not stop the service from starting
            self.data = {}

    def set(self, key, value) -> None:
        self.data[key] = value
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=1))
        except OSError:
            pass

    def clear(self, key) -> None:
        if key in self.data:
            del self.data[key]
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self.data, indent=1))
            except OSError:
                pass

    def overrides(self) -> dict:
        """Which settings the app is currently controlling (everything else is left to the system)."""
        o = {k: k in self.data for k in ("profile", "mem_sleep", "charge_limit", "dgpu_always_on")}
        o["lid_wake"] = "orig_lid_wake" in self.data
        o["auto_profile"] = "auto_profile" in self.data
        secs = self.data.get("kbd_timeout")
        o["kbd_timeout"] = secs if isinstance(secs, int) else None
        return o

    def tick_all(self) -> None:
        for name in ("auto", "kbd"):
            c = getattr(self, name, None)
            if c:
                try:
                    c.tick()
                except Exception:  # noqa: BLE001 - a failing automation must never take the service down
                    pass

    def reapply(self) -> list[str]:
        """Put saved settings back, only where needed. Returns real failures.

        A setting that is already in place is left alone. One this machine cannot take at the moment (a driver that
        is not loaded, a GPU that has gone) is kept for later and mentioned once, not reported as an error each time.
        """
        errors = []
        if getattr(self, "auto", None):
            self.auto._last = None            # power source may have changed while asleep
            self.auto.tick()
        steps = [("profile", _profile_now, perf.set_profile), ("mem_sleep", _mem_sleep_now, sleep.set_mem_sleep),
                 ("charge_limit", _charge_limit_now, battery.set_charge_limit),
                 ("dgpu_always_on", _dgpu_now, book.set_dgpu_power), ("gpu_offset", _offset_now, gpu.set_offset),
                 ("cpu_cores", _cores_now, lambda want: cores.set_cores(*want))]
        for key, now, apply in steps:
            if key not in self.data:
                continue
            want = self.data[key]
            try:
                have = now(want)
                if have is None:
                    if key not in self.unavailable:
                        self.unavailable.add(key)
                        sys.stderr.write(f"saved setting {key!r} is waiting: this machine can't take it right now\n")
                    continue
                self.unavailable.discard(key)
                if have == want:
                    continue
                apply(want)
                if now(want) != want:
                    errors.append(f"{key}: was written but did not change")
            except Exception as e:  # noqa: BLE001
                errors.append(f"{key}: {e}")
        return errors


# What each saved setting is now. None means the machine cannot take the wanted value at the moment.

def _profile_now(want):
    st = perf.state()
    if not st["available"] or want not in [c["id"] for c in st["choices"]]:
        return None
    return st["current"]


def _mem_sleep_now(want):
    st = sleep.state()["mem_sleep"]
    return st["current"] if want in st["modes"] else None


def _charge_limit_now(want):
    limits = set(battery.charge_limits())
    if not limits:
        return None
    return limits.pop() if len(limits) == 1 else -1          # batteries that disagree need writing


def _dgpu_now(want):
    return book.dgpu_always_on()


def _cores_now(want):
    st = cores.state()
    return [st["on"], st["smt"]] if st["supported"] else None


def _offset_now(want):
    st = gpu.offset_state()
    return st["offset"] if st["supported"] else None


class _TTL:
    def __init__(self, seconds: float):
        self.seconds, self.t, self.v = seconds, 0.0, None

    def get(self, fn):
        now = time.monotonic()
        if self.v is None or now - self.t > self.seconds:
            self.v, self.t = fn(), now
        return self.v


_dev_cache = _TTL(3600)
_distro_cache = _TTL(3600)
_thermal_cache = _TTL(8)
_slow_cache = _TTL(15)


def get_device() -> device.Device:
    return _dev_cache.get(device.detect)


def get_distro() -> dist.Distro:
    return _distro_cache.get(dist.detect)


def get_about(a) -> dict:
    """Versions as the background service sees them, and where every fix stands."""
    import platform
    mods = [l.split(",")[0].strip() + " " + l.split(",")[1].strip() for l in
            (sysfs.run(["dkms", "status"]).stdout or "").splitlines() if "surface-companion" in l and "," in l]
    from .hw import sleep as hwsleep
    return {"daemon_version": __version__, "python": platform.python_version(), "modules": mods,
            "sleep": hwsleep.report(),
            "fixes": [{"id": f["id"], "title": f["title"], "status": f["status"], "level": f["level"],
                       "note": f["note"] if f["level"] == "advisory" else ""}
                      for f in fixes.evaluate(_ctx())]}


def fast_state() -> dict:
    dev = get_device()
    return {
        "device": dev.to_dict(),
        "display": display.state(),
        "performance": perf.state(),
        "thermal": {**_thermal_cache.get(thermal.state)},
        "clocks": clocks.state(),
        "battery": battery.state(),
        "on_ac": automation.on_ac(),
        "sleep": sleep.state(),
        "book": ({**book.state(), "released": unplug.released() is not None} if dev.is_book or dev.has_dtx
                 else {"dtx": False, "dgpu": None}),
    }


def slow_state() -> dict:
    dev = get_device()
    return _slow_cache.get(lambda: {"pen": pen.state(), "sensors": sensors.state(), "camera": camera.state(dev.model, dev.sku, planner.active_session_users()),
                                    "dtx": planner.dtx_status(dev),
                                    "virtualcam": virtualcam.status(planner.active_session_users())})


# ------------------------------------------------------------------ action implementations

def _ctx() -> Ctx:
    return Ctx(get_device(), get_distro())


def run_background(settings: "Settings", reason: str, log: Log | None = None) -> list[dict]:
    """The background job: wait for the package manager, put saved settings back, then apply and repair fixes.
    Runs at boot, once a day, after package updates (surface-companion-repair.service) and on request."""
    import sys
    def to_both(line: str) -> None:
        sys.stderr.write(f"auto-fix ({reason}): {line}\n")
        actionlog.record(f"auto-fix ({reason}): {line}")
    log = log or to_both
    if not autofix.load(autofix.system_state_path())["enabled"]:
        log("Automatic fixes are off.")
        return []
    if not autofix.wait_for_package_manager():
        log("The package manager stayed busy; trying again later.")
        return []
    for e in settings.reapply():
        log(f"setting not restored: {e}")
    with autofix.lock():
        global _dev_cache, _distro_cache
        _dev_cache, _distro_cache = _TTL(3600), _TTL(3600)      # an update may have changed the kernel or distro
        return autofix.run(_ctx(), "system", autofix.system_state_path(), log)


def setup_preview(ctx: Ctx, fix_ids: list[str] | None = None, components: list[str] | None = None) -> list[str]:
    """What setting up would do, without doing any of it. With no fix_ids: every recommended fix."""
    out = [f"Device: {profiles.profile(ctx.dev).name}"
           + ("" if profiles.profile(ctx.dev).known else " (not listed by linux-surface: base set only)")]
    if components:
        for step in planner.plan_install(components, ctx.dev, ctx.distro).steps:
            out.append(f"Would run: {step.title}: {step.describe()}")
    for r in fixes.evaluate(ctx):
        if r["scope"] != "system" or not r["applicable"]:
            continue
        if fix_ids is None and r["level"] != "recommended":
            continue
        if fix_ids is not None and r["id"] not in fix_ids:
            continue
        if r["status"] != "available":
            out.append(f"Skip (already in place or not needed): {r['title']}")
            continue
        out.append(f"Would apply: {r['title']}" + (" (needs a restart)" if r["reboot"] else ""))
        f = fixes.get(r["id"])
        out += [f"    {line}" for line in (f.preview(ctx) if f.preview else [r["summary"]])]
    out.append("Nothing was changed.")
    return out


def diagnostics(log: Log, out_dir: str | Path | None = None) -> str:
    """Collect a support bundle; same spirit as the project's scripts/diagnostics.sh."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    outdir = Path(out_dir) if out_dir else STATE_DIR
    outdir.mkdir(parents=True, exist_ok=True)
    work = outdir / f"diag-{stamp}"
    work.mkdir()
    cmds = {
        "uname.txt": ["uname", "-a"], "lsmod.txt": ["lsmod"], "lspci.txt": ["lspci", "-nnk"],
        "lsusb.txt": ["lsusb"], "dmesg-surface.txt": ["sh", "-c", "dmesg | grep -iE 'surface|ipts|ithc|ipu|iwlwifi|mwifiex|firmware'"],
        "failed-units.txt": ["systemctl", "--failed", "--no-pager"],
        "mokutil.txt": ["mokutil", "--sb-state"],
        "modules-ssam.txt": ["sh", "-c", "ls /sys/bus/surface_aggregator/devices"],
    }
    for name, argv in cmds.items():
        r = sysfs.run(argv, timeout=30)
        (work / name).write_text(r.stdout + r.stderr)
    dmi = {k: sysfs.read(f"/sys/class/dmi/id/{k}", "") for k in
           ("sys_vendor", "product_name", "product_family", "product_sku", "bios_version", "bios_date")}
    (work / "dmi.json").write_text(json.dumps(dmi, indent=1))
    (work / "state.json").write_text(json.dumps(fast_state(), indent=1))
    (work / "os-release").write_text(sysfs.read("/etc/os-release", "") or "")
    (work / "cmdline").write_text(sysfs.read("/proc/cmdline", "") or "")
    (work / "errors.txt").write_text(errorlog.render(errorlog.entries()))          # already scrubbed when written
    try:
        (work / "actions.log").write_text(errorlog.scrub(actionlog.path().read_text(errors="replace")[-200_000:]))
    except OSError:
        pass
    archive = outdir / f"surface-diagnostics-{stamp}.tar.gz"
    with tarfile.open(archive, "w:gz") as t:
        t.add(work, arcname=work.name)
    for f in work.iterdir():
        f.unlink()
    work.rmdir()
    os.chmod(archive, 0o644)
    log(f"Wrote {archive}")
    return str(archive)


@dataclass
class Action:
    polkit: str
    fn: Callable
    job: bool = False       # long-running: runs in the background, streams output


APP_PACKAGE = "surface-companion"


def stop_click_test(a: dict) -> dict:
    """Stop reading the touchpad and remember the counts for the report."""
    touchpad.WATCH.stop()
    return touchpad.save_result(a.get("result") or {})


def build(settings: Settings) -> dict[str, Action]:
    auto = settings.auto = automation.AutoProfile(settings)
    kbd = settings.kbd = automation.KbdTimeout(settings)
    keeper = settings.ram = ram.Keeper(settings)
    def persist(key, fn, on_system=None):
        """Apply a setting and remember it. The value "system" instead hands control back: the app stops
        overriding it (and stops re-applying it after resume), optionally resetting it first."""
        def run(a):
            if a.get(key) == "system":
                if on_system:
                    try:
                        on_system()
                    except Exception:  # noqa: BLE001 - e.g. no charge limit on this battery; still release control
                        pass
                settings.clear(key)
                return
            fn(a)
            settings.set(key, a[key] if key in a else None)
        return run

    _persist_profile = persist("profile", lambda a: perf.set_profile(a["profile"]))

    def drop_charger_rule():
        """The app now picks the profile, so the older "profile follows the charger" rule must not switch it too."""
        if not is_managed(baseset.PROFILE_RULE):
            return
        try:
            baseset.profiles_revert(_ctx(), lambda line: None)
        except Exception as e:  # noqa: BLE001 - the rule file is gone first, and udev notices that by itself
            errorlog.record("power modes: old charger rule", exc=e, level="warning")
        autofix.record_manual_revert(autofix.system_state_path(), "power-profiles")    # never put back unasked

    def set_profile(a):
        _persist_profile(a)          # a fixed choice, or "system", both end automatic switching
        auto.disable()
        settings.clear("power_modes")
        if a.get("profile") != "system":
            drop_charger_rule()

    def set_auto_profile(a):
        settings.clear("power_modes")                        # a hand-made pair of profiles replaces a power mode
        auto.configure(a["battery"], a["ac"])
        if (a["battery"], a["ac"]) != ("system", "system"):
            drop_charger_rule()

    def set_power_modes(a):
        """Windows-style modes, one for each power source: see powermodes.py."""
        modes = powermodes.validate(a)
        if all(m == "system" for m in modes.values()):
            settings.clear("power_modes")
            auto.disable()
            return
        st = perf.state()
        if not st["available"]:
            raise RuntimeError("This kernel does not expose a performance profile, which the power modes are built on")
        ids = [c["id"] for c in st["choices"]]
        settings.set("power_modes", modes)
        errors = []
        if throttle.supported():
            for src in powermodes.SOURCES:
                if modes[src] != "system":
                    try:
                        throttle.configure(src, {"preset": powermodes.MODES[modes[src]][4]})
                    except Exception as e:  # noqa: BLE001 - the profile and energy bias still apply
                        errors.append(str(e))
        auto.configure(powermodes.profile_for(modes["battery"], ids), powermodes.profile_for(modes["ac"], ids))
        drop_charger_rule()
        if errors:
            raise RuntimeError("The power mode is set, but the CPU limits could not follow: " + "; ".join(errors))

    def default_power_modes():
        """After first-run setup: the modes Windows starts with (Balanced on both), unless you already chose something."""
        if any(k in settings.data for k in baseset.APP_PROFILE_KEYS) or not perf.state()["available"]:
            return
        # "Performance when plugged in, balanced on battery" may just have been applied as a fix: the same thing, as
        # power modes you can see and change
        follows = is_managed(baseset.PROFILE_RULE)
        try:
            set_power_modes({"ac": "performance", "battery": "balanced"} if follows else dict(powermodes.DEFAULT))
        except Exception as e:  # noqa: BLE001
            errorlog.record("power modes: default", exc=e, level="warning")

    def finish_setup(a):
        autofix.finish_setup(autofix.system_state_path())
        default_power_modes()

    def set_kbd_timeout(a):
        v = a["seconds"]
        kbd.configure(None if v == "system" else int(v))

    def set_lid_wake(a):
        if "orig_lid_wake" not in settings.data:             # remember what the system had, to give it back later
            cur = sleep.state()["lid_wake"]
            if cur is not None:
                settings.set("orig_lid_wake", cur)
        sleep.set_lid_wake(bool(a["enabled"]))

    def sleep_system(a):
        """Hand all of sleep back to the system: sleep mode, lid action and lid wake."""
        settings.clear("mem_sleep")
        sleep.set_lid_action("default")
        orig = settings.data.get("orig_lid_wake")
        if orig is not None:
            try:
                sleep.set_lid_wake(bool(orig))
            except Exception:  # noqa: BLE001
                pass
        settings.clear("orig_lid_wake")

    def get_tuning(a):
        out = {"cpu": clocks.cpu(), "rapl": gpu.rapl(), "profile": perf.state().get("current"), "gpu": gpu.nvidia(), "igpu": gpu.intel(),
               "load": cores.load(), "cores": cores.state(),
               "throttled": sysfs.read_int(f"{cores.CPU}/cpu0/thermal_throttle/package_throttle_count")}
        if not a.get("light"):                 # recording leaves this out, to disturb the game as little as possible
            out["offset"] = gpu.offset_state()
        return out

    def set_cpu_cores(a):
        count, smt = a.get("cores"), a.get("smt")
        if not isinstance(count, int) or isinstance(count, bool) or not isinstance(smt, bool):
            raise ValueError("Expected a number of cores and whether to use two threads per core")
        cores.set_cores(count, smt)
        st = cores.state()
        if count == st["cores"] and (smt or not st["smt_possible"]):
            settings.clear("cpu_cores")        # everything on is how the machine starts anyway
        else:
            settings.set("cpu_cores", [st["on"], st["smt"]])

    def set_gpu_offset(a):
        mhz = a.get("offset")
        if not isinstance(mhz, int) or isinstance(mhz, bool):
            raise ValueError("The offset is a whole number of MHz")
        gpu.set_offset(mhz)
        if mhz:
            settings.set("gpu_offset", mhz)
        else:
            settings.clear("gpu_offset")           # factory clocks: nothing left to put back

    def set_dgpu(a):
        on = bool(a["dgpu_always_on"])
        book.set_dgpu_power(on)
        if on:
            settings.set("dgpu_always_on", True)
        else:
            settings.clear("dgpu_always_on")      # auto = the system decides

    def apply_fix(a, log):
        f = fixes.get(a["id"])
        if f.scope != "system" or not f.apply:
            raise RuntimeError("This fix is not applied by the background service")
        clash = fixes.conflict_for(f.id, _ctx())
        if clash:
            raise RuntimeError(clash)
        opts = a.get("options") or {}
        if not isinstance(opts, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in opts.items()):
            raise ValueError("Invalid options")
        ctx = _ctx()
        ctx.options = dict(opts)                 # the fix itself checks these against what it detected
        try:
            with autofix.lock(waiting=lambda: log("Waiting for the background fixes to finish…")):
                changed = run_fix(f, ctx, log)
        except WaitingForUser as e:
            autofix.record_waiting(autofix.system_state_path(), f.id, f.title, str(e))
            raise
        except Exception as e:
            autofix.record_failure(autofix.system_state_path(), f.id, f.title, str(e) or e.__class__.__name__)
            raise
        autofix.record_manual_apply(autofix.system_state_path(), f.id, opts)
        if not changed:
            return f"{f.title}: already in place"
        return f"{f.title}: done" + (" (restart to finish)" if f.reboot else "")

    def get_fixes(a):
        rows = fixes.evaluate(_ctx())
        why = autofix.failed(autofix.system_state_path())
        for r in rows:
            if r["status"] == "available" and r["id"] in why:
                r["failed"] = why[r["id"]] or "The last attempt did not work"
        return rows

    def dry_run(a):
        ids, comps = a.get("fixes"), a.get("components")
        for v in (ids, comps):
            if v is not None and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
                raise ValueError("Expected a list of names")
        return setup_preview(_ctx(), ids, comps or [])

    def revert_fix(a, log):
        f = fixes.get(a["id"])
        if not f.revert:
            raise RuntimeError("This fix cannot be undone from here")
        with autofix.lock():
            f.revert(_ctx(), log)
        autofix.record_manual_revert(autofix.system_state_path(), f.id)     # never put back automatically
        return f"{f.title}: undone"

    def write_installer(a, log):
        for k in ("iso", "device", "confirm"):
            if not isinstance(a.get(k), str) or not a[k]:
                raise ValueError(f"Missing {k}")
        sha = a.get("sha256")
        if sha is not None and not (isinstance(sha, str) and re.fullmatch(r"[0-9a-fA-F]{0,64}", sha)):
            raise ValueError("Invalid checksum")
        try:
            r = media.write_iso(a["iso"], a["device"], a["confirm"], log, expected_sha256=sha or None)
        except media.MediaError as e:
            raise RuntimeError(str(e)) from e
        return f"Written to {r['device']} and verified."

    def list_usb_drives(a):
        try:
            return media.usb_drives()
        except media.MediaError as e:
            raise RuntimeError(str(e)) from e

    def get_password_prompts(a):
        return {"ask": passwordless.asks(a["_uid"])}          # "_uid" is set by the daemon, never taken from the caller

    def set_password_prompts(a):
        passwordless.set_asks(a["_uid"], bool(a["ask"]))

    def get_autofix(a):
        return autofix.summary(autofix.system_state_path())

    def set_autofix(a):
        autofix.set_enabled(autofix.system_state_path(), bool(a["enabled"]))

    def start_updates(a):
        if a.get("force"):
            s = updates.load()
            s["force"] = True
            updates.save(s)
        sysfs.run(["systemctl", "start", "--no-block", "surface-companion-update.service"], timeout=20)

    def set_fix_keep(a):
        f = fixes.get(str(a["id"]))
        if f.level == "advisory" or not f.apply:
            raise ValueError("Only fixes the app can apply can be kept applied")
        autofix.set_keep(autofix.system_state_path(), f.id, bool(a["keep"]))

    def app_update_status(a):
        return updates.app_status(get_distro().family)

    def set_update_channel(a):
        return updates.set_channel(str(a.get("channel", "")))

    def install_app_update(a):
        if get_distro().family != "debian":
            raise ValueError("Installing the app from here works on Ubuntu, Kubuntu and Debian. Download the release instead.")
        sysfs.run(["systemd-run", "--no-block", "--unit=surface-companion-app-update", "--collect",
                   "/usr/bin/surface-companiond", "--update-app"], timeout=20)

    def retry_fix(a):
        autofix.clear_failure(autofix.system_state_path(), str(a["id"]))

    def run_autofix(a, log):
        events = run_background(settings, "requested", log)
        return f"{len(events)} change{'s' if len(events) != 1 else ''}" if events else "Nothing to do."

    def do_install(a, log):
        plan = planner.plan_install(a["ids"], get_device(), get_distro())
        if plan.level == "unsupported" and not a.get("accept_unsupported"):
            raise ValueError("This system is not officially supported. The warning must be accepted first.")
        ok = planner.run_plan(plan, log, dry_run=bool(a.get("dry_run")))
        if not ok:
            raise RuntimeError("Installation did not complete")
        return "Restart to finish." if plan.reboot and not a.get("dry_run") else "Complete."

    def do_updates(a, log):
        for n in a["pkgs"]:
            if not re.fullmatch(r"[a-z0-9][a-z0-9+._-]*", str(n)):
                raise ValueError(f"Invalid package name: {n!r}")
        d = get_distro()
        dry = bool(a.get("dry_run"))
        # Updating the app restarts this service, which would kill a package manager started from it half way through.
        # So the app's own package is installed from a unit of its own, after everything else.
        own = APP_PACKAGE in a["pkgs"] and d.family in ("debian", "fedora") and not d.immutable
        pkgs = [p for p in a["pkgs"] if not (own and p == APP_PACKAGE)]
        result = "Complete."
        if pkgs or not own:
            plan = planner.plan_update(d, pkgs)
            if not planner.run_plan(plan, log, dry_run=dry):
                raise RuntimeError("Update did not complete")
            result = "Restart to finish." if plan.reboot else "Complete."
        if own:
            argv = planner.plan_update(d, [APP_PACKAGE]).steps[0].argv
            log("Surface Companion updates itself in the background.")
            if not dry:
                _run(["systemd-run", "--collect", "--unit=surface-companion-selfupdate",
                      "--setenv=DEBIAN_FRONTEND=noninteractive", *argv], log)
            result += " Surface Companion reopens by itself when its own update is done."
        return result

    def _run(argv, log, cwd=None, check=True):
        log("$ " + " ".join(argv))
        rc = planner._stream(argv, log, cwd=cwd)
        if rc and check:
            raise RuntimeError(f"{argv[0]} failed ({rc})")
        return rc

    def _community(a):
        drv = community.by_id(a["id"])
        if drv not in community.for_device(get_device()):
            raise ValueError("That driver is not for this device")
        return drv

    def install_community(a, log):
        drv = _community(a)
        if not a.get("accept_risk"):
            raise ValueError("The risk warning must be accepted first.")
        if drv.mode != "dkms":
            raise ValueError("This driver's installer runs as your user, not from the background service.")
        src = community.fetch(drv, STATE_DIR / "community", log)
        community.dkms_install(drv, get_device(), src, get_distro().family, log, _run)
        return "Installed. Restart, then test the cameras."

    def remove_community(a, log):
        drv = _community(a)
        if drv.mode != "dkms":
            raise ValueError("Undo this driver from its own installer (it runs as your user).")
        community.dkms_remove(drv, log, _run)
        return "Removed. Restart to finish."

    def get_community(a):
        out = []
        for drv in community.for_device(get_device()):
            out.append({"id": drv.id, "title": drv.title, "summary": drv.summary, "risks": drv.risks,
                        "url": drv.url, "commit": drv.commit, "mode": drv.mode, "license": drv.license,
                        "language": drv.language, "not_included": drv.not_included, "repo": drv.repo,
                        "installed": community.installed(drv)})
        return out

    def install_nvidia(a, log):
        pl = nvidia.plan(get_device(), get_distro())
        if pl["blockers"]:
            raise RuntimeError(" ".join(pl["blockers"]))
        if pl["interactive"]:
            raise RuntimeError("This has to run in a terminal where you can answer the installer's questions (Secure Boot "
                               "keys or an AUR build).")
        steps = [planner.Step(s["title"], s["kind"], argv=s["argv"]) for s in pl["steps"]]
        if not planner.run_plan(planner.Plan(steps=steps), log):
            raise RuntimeError("Installing the NVIDIA driver did not complete")
        return "Installed. Restart to start using the NVIDIA driver."

    def rescan_dgpu(a, log):
        res = unplug.restore(log)
        if res["result"] in ("missing", "unknown", "stuck"):
            raise RuntimeError(res["message"])
        return res["message"]

    def close_dgpu_holders(a, log):
        res = unplug.close_holders(log)
        if res["left"]:
            raise RuntimeError(f"The GPU is still open in {book.describe_users(res['left'])}, which this app will not "
                               "close. Restart the computer to get the GPU back.")
        return rescan_dgpu(a, log)

    def run_stress(a, log):
        res = stress.run(int(a.get("seconds", 30)), log, cpu=bool(a.get("cpu", True)), gpu=str(a.get("gpu") or ""))
        return json.dumps(res)

    def check_updates(a, log):
        log("Checking for updates...")
        return json.dumps(planner.check_updates(get_distro()))

    def setup_repo(a, log):
        d = get_distro()
        if planner.assess(get_device(), d)["level"] == "blocked" or d.immutable or d.family not in ("debian", "fedora", "arch"):
            raise RuntimeError("The repository can't be set up automatically on this system.")
        plan = planner.Plan(steps=planner.repo_steps_for(d))
        if not planner.run_plan(plan, log):
            raise RuntimeError("Setting up the repository did not complete")
        return "Repository is set up. Check for updates again."

    return {
        # reads
        "get_state": Action(POLKIT_READ, lambda a: {**fast_state(), "overrides": settings.overrides(),
                                                    "auto_profile_config": settings.data.get("auto_profile"),
                                                    "power_modes": settings.data.get("power_modes"),
                                                    "power_mode_options": powermodes.options()}),
        "get_slow_state": Action(POLKIT_READ, lambda a: slow_state()),
        "get_fixes": Action(POLKIT_READ, get_fixes),
        "dry_run": Action(POLKIT_READ, dry_run),
        "get_software": Action(POLKIT_READ, lambda a: {
            "distro": get_distro().to_dict(),
            "system": planner.system_status(get_device(), get_distro()),
            "assessment": planner.assess(get_device(), get_distro()),
            "nvidia": nvidia.info(),
            "components": planner.component_status(get_device(), get_distro())}),
        "get_community": Action(POLKIT_READ, get_community),
        "get_nvidia": Action(POLKIT_READ, lambda a: {**nvidia.info(), "plan": nvidia.plan(get_device(), get_distro())}),
        "get_diagnostics": Action(POLKIT_READ, lambda a: diag.collect(
            get_device(), get_distro(), {k: v for k, v in (a.get("answers") or {}).items() if isinstance(v, bool)},
            fixes_rows=fixes.evaluate(_ctx()))),
        "list_tests": Action(POLKIT_READ, lambda a: [{"id": i, "title": systemtest.TITLES[i]} for i in systemtest.check_ids()]),
        "run_test": Action(POLKIT_READ, lambda a: systemtest.run_check(a["id"], systemtest.Ctx(get_device(), get_distro()))),
        "get_kernel": Action(POLKIT_READ, lambda a: planner.kernel_status(get_device(), get_distro())),
        "plan_install": Action(POLKIT_READ, lambda a: planner.plan_install(a["ids"], get_device(), get_distro()).to_dict()),
        # hardware controls
        "set_brightness": Action(POLKIT_CONTROL, lambda a: display.set_screen_percent(a["percent"])),
        "set_keyboard": Action(POLKIT_CONTROL, lambda a: display.set_keyboard_level(a["level"])),
        "set_profile": Action(POLKIT_CONTROL, set_profile),
        "set_auto_profile": Action(POLKIT_CONTROL, set_auto_profile),
        "set_power_modes": Action(POLKIT_CONTROL, set_power_modes),
        "set_kbd_timeout": Action(POLKIT_CONTROL, set_kbd_timeout),
        "sleep_system": Action(POLKIT_CONTROL, sleep_system),
        "set_mem_sleep": Action(POLKIT_CONTROL, persist("mem_sleep", lambda a: sleep.set_mem_sleep(a["mem_sleep"]))),
        "set_lid_wake": Action(POLKIT_CONTROL, set_lid_wake),
        "set_lid_action": Action(POLKIT_CONTROL, lambda a: sleep.set_lid_action(a["action"])),
        "set_charge_limit": Action(POLKIT_CONTROL, persist("charge_limit", lambda a: battery.set_charge_limit(a["charge_limit"]),
                                                           on_system=lambda: battery.set_charge_limit(100))),
        "set_dgpu_power": Action(POLKIT_CONTROL, set_dgpu),
        "restart_touch": Action(POLKIT_CONTROL, lambda a: pen.restart_service()),
        "sleep_now": Action(POLKIT_CONTROL, lambda a: sleep.suspend_now(a.get("kind", "suspend"))),
        "sleep_test_start": Action(POLKIT_CONTROL, lambda a: sleeptest.start()),
        "sleep_test_result": Action(POLKIT_READ, lambda a: sleeptest.result()),
        # the touchpad click test. Reading is not asked about (or recorded) as it happens several times a second,
        # and there is nothing to read unless somebody allowed to has started it.
        "clicktest_start": Action(POLKIT_CONTROL, lambda a: touchpad.WATCH.start()),
        "clicktest_read": Action(POLKIT_READ, lambda a: touchpad.WATCH.read(int(a.get("since", 0)))),
        "clicktest_stop": Action(POLKIT_CONTROL, stop_click_test),
        "detach_clipboard": Action(POLKIT_DETACH, lambda a: book.detach(bool(a.get("force", False)))),
        "set_virtualcam": Action(POLKIT_CONTROL, lambda a: virtualcam.set_running(bool(a["on"]), planner.active_session_users())),
        "get_dgpu_users": Action(POLKIT_READ, lambda a: book.dgpu_users()),
        "get_gpu_stuck": Action(POLKIT_READ, lambda a: unplug.stuck_info()),
        "close_dgpu_holders": Action(POLKIT_CONTROL, close_dgpu_holders, job=True),
        # privileged jobs
        "list_usb_drives": Action(POLKIT_READ, list_usb_drives),
        "write_installer": Action(POLKIT_ADMIN, write_installer, job=True),
        "get_tuning": Action(POLKIT_READ, get_tuning),
        "set_gpu_offset": Action(POLKIT_ADMIN, set_gpu_offset),
        "set_cpu_cores": Action(POLKIT_CONTROL, set_cpu_cores),
        "get_password_prompts": Action(POLKIT_READ, get_password_prompts),
        "set_password_prompts": Action(POLKIT_ADMIN, set_password_prompts),
        "get_autofix": Action(POLKIT_READ, get_autofix),
        "get_ram": Action(POLKIT_READ, lambda a: keeper.state()),
        "set_ram_manager": Action(POLKIT_CONTROL, lambda a: settings.set("ram_manager", bool(a["on"]))),
        "compress_ram": Action(POLKIT_CONTROL, lambda a, log: ram.compress_now(log), job=True),
        "get_throttle": Action(POLKIT_READ, lambda a: throttle.state()),
        "set_throttle": Action(POLKIT_CONTROL, lambda a: throttle.configure(a["source"], a["setting"])),
        "get_updates": Action(POLKIT_READ, lambda a: updates.load()),
        "get_about": Action(POLKIT_READ, get_about),
        "app_update_status": Action(POLKIT_READ, app_update_status),
        "install_app_update": Action(POLKIT_ADMIN, install_app_update),
        "set_update_channel": Action(POLKIT_ADMIN, set_update_channel),
        "get_errors": Action(POLKIT_READ, lambda a: errorlog.entries()),
        "clear_errors": Action(POLKIT_ADMIN, lambda a: errorlog.clear()),
        "get_kernels": Action(POLKIT_READ, lambda a: kernels.state()),
        "pin_kernel": Action(POLKIT_ADMIN, lambda a, log: kernels.pin(str(a["release"]), log), job=True),
        "remove_kernels": Action(POLKIT_ADMIN, lambda a, log: kernels.remove([str(r) for r in a["releases"]], log), job=True),
        "unpin_kernel": Action(POLKIT_ADMIN, lambda a, log: kernels.unpin(log), job=True),
        # no password: it only starts the run an administrator already switched on
        "check_updates_on_login": Action(POLKIT_READ, lambda a: start_updates({})),
        "run_updates_now": Action(POLKIT_CONTROL, lambda a: start_updates({"force": True})),
        "set_updates": Action(POLKIT_ADMIN, lambda a: updates.configure(a.get("enabled"), a.get("parts"))),
        "set_autofix": Action(POLKIT_ADMIN, set_autofix),
        "finish_setup": Action(POLKIT_ADMIN, finish_setup),
        "set_fix_keep": Action(POLKIT_ADMIN, set_fix_keep),
        "retry_fix": Action(POLKIT_ADMIN, retry_fix),
        "run_autofix": Action(POLKIT_ADMIN, run_autofix, job=True),
        "apply_fix": Action(POLKIT_ADMIN, apply_fix, job=True),
        "revert_fix": Action(POLKIT_ADMIN, revert_fix, job=True),
        "install": Action(POLKIT_ADMIN, do_install, job=True),
        "setup_repo": Action(POLKIT_ADMIN, setup_repo, job=True),
        "stress_test": Action(POLKIT_CONTROL, run_stress, job=True),
        "rescan_dgpu": Action(POLKIT_CONTROL, rescan_dgpu, job=True),
        "install_nvidia": Action(POLKIT_ADMIN, install_nvidia, job=True),
        "install_community": Action(POLKIT_ADMIN, install_community, job=True),
        "remove_community": Action(POLKIT_ADMIN, remove_community, job=True),
        "check_updates": Action(POLKIT_READ, check_updates, job=True),
        "apply_updates": Action(POLKIT_ADMIN, do_updates, job=True),
        "diagnostics": Action(POLKIT_ADMIN, lambda a, log: diagnostics(log), job=True),
    }
