"""One full diagnostic run: every health check, the Windows-parity score, the state of every fix and the evidence a
bug report needs, written as a single plain-text file.

Read-only. It runs the same checks the System test page runs, plus the details that explain a failure (sleep log of
the previous start-up, the GPU on the PCI bus, drivers that did not load). No host name, user name, account or file
under a home folder is included; only the device model, the OS and kernel, and system logs.
"""
from __future__ import annotations

import datetime
import re
from pathlib import Path

from . import __version__, actionlog, errorlog, parity, records, systemtest, sysfs, updates
from .hw import book, touchpad
from .device import Device
from .pkg import distro as dist

SECTION = "=" * 72


def _cmd(argv: list[str], keep: int = 40, timeout: float = 20) -> str:
    r = sysfs.run(argv, timeout=timeout)
    if r.returncode == 127 and (r.stderr or "").startswith("[Errno 2]"):
        return f"({argv[0]} is not installed)"
    text = (r.stdout or r.stderr or "").strip()
    if r.returncode != 0 and not text:
        return f"({argv[0]} did not run)"
    return "\n".join(text.splitlines()[-keep:]) or "(no output)"


def _scrub(text: str) -> str:
    """Take personal strings out of log text: home folders, user names and the computer's name (the same rules as the
    bug log), plus MAC addresses, serial numbers, disk and graphics-card IDs and the user name inside mount unit names."""
    text = errorlog.scrub(text)
    text = re.sub(r"/run/media/[^/\s]+", "/run/media/USER", text)
    text = re.sub(r"\b([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b", "XX:XX:XX:XX:XX:XX", text)
    text = re.sub(r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", "GPU-REDACTED", text)
    text = re.sub(r"(?i)\b((?:PART)?UUID[=: ]+|by-(?:part)?uuid/)[0-9a-f][0-9a-f-]{6,}[0-9a-f]", r"\1REDACTED", text)
    return re.sub(r"(?i)(serial[ _-]?(?:number)?[=: ]+)\S+", r"\1REDACTED", text)


def section(title: str, body) -> str:
    """`body` is text, or a function that gives it: a probe that fails says so in its own part of the report instead
    of leaving no report at all."""
    if callable(body):
        try:
            body = body()
        except Exception as e:  # noqa: BLE001 - this report is read when things are already going wrong
            body = f"(this part could not be collected: {type(e).__name__}: {e})"
    return f"{SECTION}\n{title}\n{SECTION}\n{_scrub(body).rstrip()}\n"


def run_checks(dev: Device, distro: dist.Distro) -> dict[str, dict]:
    ctx = systemtest.Ctx(dev, distro)
    return {i: systemtest.run_check(i, ctx) for i in systemtest.check_ids()}


def collect(dev: Device, distro: dist.Distro, answers: dict[str, bool] | None = None,
            results: dict[str, dict] | None = None, fixes_rows: list[dict] | None = None) -> str:
    """The whole report as text. `answers` are the person's yes/no replies by checklist item id."""
    from .hw import sleep as hwsleep, sleeptest
    results = results if results is not None else run_checks(dev, distro)
    now = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    out = [f"Surface Companion diagnostic report\nApp version: {__version__}\nDate: {now}\n"
           f"Device: {dev.model or '?'} ({dev.sku or 'no SKU'})\nKernel: {dev.kernel}"
           f" ({'linux-surface' if dev.surface_kernel else 'not the linux-surface kernel'})\n"
           f"System: {distro.id or '?'} ({distro.family})\n"]
    out.append(section("WINDOWS PARITY", lambda: parity.report_section(parity.score(dev, results, answers))))
    out.append(section("HEALTH CHECKS", lambda: systemtest.report_text(list(results.values()))))
    if fixes_rows:
        out.append(section("FIXES", lambda: "\n".join(
            f"{f['id']}: {f['status']}" + (f" ({f['note']})" if f.get("note") and f["status"] in ("advisory", "failed") else "")
            for f in fixes_rows)))

    def sleep_part():
        sl = hwsleep.report()
        return "\n".join(
            [f"lockdown: {sl['lockdown']}", f"states: {sl['state']}", f"mem_sleep: {sl['mem_sleep']}",
             f"disk: {sl['disk']}", f"resume argument: {sl['resume'] or 'none'}", "",
             "Sleep-related kernel lines of the previous start-up (where a failed wake leaves its reason):"]
            + (["  " + ln for ln in sl["previous_boot"]] or ["  (none, or the log is not kept)"]))

    def sleep_test_part():
        test = sleeptest.result()
        return "\n".join([f"{_when(test.get('t'))}: " if test.get("t") else "", test["state"] + ": " + test["message"]]
                         + ["  " + ln for ln in test.get("log", [])]).strip()

    def modules_part():
        mods = [m.split()[0] for m in (sysfs.read("/proc/modules", "") or "").splitlines()
                if re.match(r"(surface|nvidia|nouveau|i915|iptsd|ipts|v4l2loopback|mwifiex|ath10k|marvell)", m)]
        return "\n".join([_cmd(["mokutil", "--sb-state"], 3), _cmd(["dkms", "status"], 20), "",
                          "Loaded: " + (", ".join(sorted(mods)) or "none of interest")])

    def memory_part():
        from .hw import posture, ram
        m, z = ram.meminfo(), ram.zram()
        held = (f"holding {ram.size(z['stored'])} in {ram.size(z['takes'])}, room for {ram.size(z['free'])} more" if z
                else "not set up")                        # no program names: reports get passed around
        return "\n".join([f"memory: {ram.size(m['total'])}, {ram.size(m['available'])} free",
                          f"compressed memory: {held}", f"closes a program when full: {ram.guard() or 'nothing'}",
                          f"tablet mode: {posture.tablet_mode()}"])

    out.append(section("MEMORY", memory_part))
    out.append(section("SLEEP AND HIBERNATE", sleep_part))
    out.append(section("SLEEP TEST", sleep_test_part))
    out.append(section("TOUCHPAD", touchpad.report_text))
    out.append(section("SECURE BOOT AND MODULES", modules_part))
    out.append(section("GRAPHICS CARDS", lambda: "\n".join([
        _cmd(["lspci", "-nnk", "-d", "::0300"], 20), _cmd(["lspci", "-nnk", "-d", "10de::"], 20),
        # asking a driver that is waiting on a removed GPU could hang the report
        "nvidia-smi: not asked, the driver is waiting on a removed GPU" if book.stuck()
        else _cmd(["nvidia-smi", "-L"], 6)])))
    if dev.is_book or dev.has_dtx:
        out.append(section("DETACHING THE SCREEN", _detach_part))
    out.append(section("LAST NVIDIA GPU RECOVERY THAT DID NOT WORK", _gpu_record))
    out.append(section("UPDATES", _updates))
    out.append(section("HARDWARE ERRORS THIS START-UP (last 40)", _kernel_errors))
    out.append(section("FAILED SERVICES", lambda: _cmd(["systemctl", "--failed", "--no-legend", "--plain"], 20)))
    out.append(section("THE SOFTWARE'S OWN ERROR LOG", _own_errors))
    out.append(section("WHAT THE APP CHANGED RECENTLY", _recent_actions))
    return "\n".join(out)


def _kernel_errors() -> str:
    r = sysfs.run(["journalctl", "-k", "-b", "-p", "warning", "--no-pager", "-o", "cat"], timeout=20)
    text = (r.stdout or "").strip()
    keep = [ln for ln in text.splitlines() if re.search(r"(?i)surface|ipts|iptsd|nvrm|nvidia|i915|firmware|ath10k|mwifiex|"
                                                       r"pciehp|sdtx|aggregator|acpi", ln)]
    return "\n".join(keep[-40:]) or "(none found, or the log needs administrator rights to read)"


def _own_errors() -> str:
    try:
        return errorlog.render(errorlog.entries(limit=10)) or "(empty)"
    except Exception:  # noqa: BLE001 - a report must still be written when this log is unreadable
        return "(the error log could not be read)"


def _when(t) -> str:
    try:
        return datetime.datetime.fromtimestamp(float(t)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def _detach_part() -> str:
    from .hw import unplug
    handlers = [ln.strip() for ln in (sysfs.read(unplug.DTX_CONF, "") or "").splitlines()
                if ln.strip().startswith(("[handler.", "exec"))]
    return "\n".join([f"GPU off the bus for a detach: {unplug.released() or 'no'}",
                      f"driver waiting on a removed GPU: {'yes' if book.stuck() else 'no'}",
                      "detach daemon handlers: " + (" ".join(handlers) or "none configured"),
                      _cmd(["journalctl", "-u", unplug.DTX_DAEMON, "-b", "-n", "30", "--no-pager", "-o", "cat"], 20)])


def _gpu_record() -> str:
    rec = records.load(book.GPU_RECORD)
    if not rec:
        return "(none recorded)"
    return f"{_when(rec.get('t'))}: {rec.get('result', '?')}\n{rec.get('message', '')}"


def _updates() -> str:
    """The update settings and how the last run went: the notification only shows the first line of a failure."""
    st = updates.load()
    lines = [f"automatic updates: {'on' if st.get('enabled') else 'off'}; channel: {st.get('channel', 'stable')}; "
             f"parts: {', '.join(k for k, v in sorted(st.get('parts', {}).items()) if v) or 'none'}"]
    res = st.get("result") or {}
    if res:
        lines.append(f"last run: {_when(res.get('t'))}; updated: {res.get('updated')}")
        lines += ["error: " + str(e) for e in res.get("errors", [])]
        lines += ["warning: " + str(e) for e in res.get("warnings", [])]
    else:
        lines.append("no update run recorded")
    return "\n".join(lines)


def _recent_actions(keep: int = 40) -> str:
    try:
        return "\n".join(actionlog.path().read_text(errors="replace").splitlines()[-keep:]) or "(empty)"
    except OSError:
        return "(no log)"


def default_name(dev: Device) -> str:
    model = re.sub(r"[^A-Za-z0-9]+", "-", dev.model or "surface").strip("-").lower()
    return f"surface-companion-report-{model}-{datetime.date.today().isoformat()}.txt"


def write(path: str | Path, text: str) -> Path:
    p = Path(path)
    if p.is_dir():
        raise IsADirectoryError(str(p))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p
