"""A sleep test that needs nobody to wake the computer.

An alarm is set on the real-time clock and the computer then suspends the ordinary way, through systemd, so the
distribution's and drivers' sleep scripts run as they do when the lid closes. A note goes to disk first: if the
computer never wakes and is switched off by hand, the next start-up finds the note and knows what happened."""
from __future__ import annotations

import re
import time

from .. import records, sysfs
from . import sleep

RECORD = "sleep-test.json"
ALARM = "/sys/class/rtc/rtc0/wakealarm"
CLOCK = "/sys/class/rtc/rtc0/since_epoch"
SECONDS = 30
TOO_SOON = 10       # asleep for less than this: something woke it almost at once
TOO_LATE = 10       # this long past the alarm: it took a key, the lid or the power button
PROBLEM = re.compile(r"fail|error|returns -|timed? ?out", re.I)
ABOUT_SLEEP = re.compile(r"PM:|NVRM|suspend|resume", re.I)


def _clocks() -> tuple[float, float]:
    """(time since start-up including time asleep, without it)"""
    return time.clock_gettime(time.CLOCK_BOOTTIME), time.clock_gettime(time.CLOCK_MONOTONIC)


def unavailable() -> str:
    """Why the test can't run on this computer, or ""."""
    if not sysfs.p(ALARM).exists() or sysfs.read_int(CLOCK) is None:
        return "This computer's clock can't wake it by itself, so the sleep test can't run."
    return ""


def _set_alarm(at: int) -> None:
    sysfs.write(ALARM, "0")                  # an alarm that is already set must be cleared before a new one
    if at:
        sysfs.write(ALARM, str(at))


def start(seconds: int = SECONDS) -> dict:
    why = unavailable()
    if why:
        raise RuntimeError(why)
    _set_alarm(sysfs.read_int(CLOCK) + seconds)
    boot, mono = _clocks()
    rec = {"boot": records.boot_id(), "t": time.time(), "seconds": seconds, "boottime": boot, "monotonic": mono}
    records.save(RECORD, rec)
    try:
        sleep.suspend_now("suspend")          # returns once the request is queued, not after waking
    except Exception as e:
        _decide(rec, "no-sleep", f"The system would not go to sleep: {e}")
        raise
    return {"seconds": seconds}


def _decide(rec: dict, state: str, message: str, log: list[str] | None = None) -> dict:
    done = {**rec, "state": state, "message": message, "log": (log or [])[-15:]}
    records.save(RECORD, done)
    try:
        _set_alarm(0)
    except OSError:
        pass                                  # not root: the alarm has fired or will do no harm
    return {k: done[k] for k in ("state", "message", "log", "t")}


def _journal(args: list[str], keep) -> list[str]:
    r = sysfs.run(["journalctl", "-k", "--no-pager", "--no-hostname", "-o", "short-monotonic", *args], timeout=20)
    if r.returncode != 0:
        return []
    return [ln[:200] for ln in r.stdout.splitlines() if keep(ln)]


def _sleep_line(line: str) -> bool:
    return any(k.lower() in line.lower() for k in sleep.SLEEP_LINE)


def _load() -> dict | None:
    """The saved test, if it has the shape this writes."""
    rec = records.load(RECORD)
    if not rec or not isinstance(rec.get("boot"), str):
        return None
    if rec.get("state"):
        log = rec.get("log", [])
        if not isinstance(rec["state"], str) or not isinstance(log, list):
            return None
        return {**rec, "message": str(rec.get("message", "")), "log": [str(x) for x in log],
                "t": rec["t"] if records.stamp(rec.get("t")) else None}
    if not records.stamp(rec.get("t")) or not all(records.number(rec.get(k)) for k in ("seconds", "boottime", "monotonic")):
        return None
    return rec


def result() -> dict:
    """How the last test went. state: none, running, passed, early, late, errors, no-sleep or no-wake."""
    rec = _load()
    if rec is None:
        return {"state": "none", "message": "The sleep test has not been run."}
    if rec.get("state"):
        return {"state": rec["state"], "message": rec.get("message", ""), "log": rec.get("log", []), "t": rec.get("t")}
    if rec["boot"] != records.boot_id():
        log = _journal(["-b", rec["boot"].replace("-", ""), "-n", "600"], _sleep_line)[-15:]
        return _decide(rec, "no-wake", "The computer did not wake up by itself and had to be switched off.", log)
    boot, mono = _clocks()
    waited = boot - rec["boottime"]
    slept = waited - (mono - rec["monotonic"])
    if slept < 1:
        if waited < rec["seconds"] + 15:
            return {"state": "running", "message": "Going to sleep…"}
        return _decide(rec, "no-sleep", "The computer did not go to sleep.",
                       _journal([f"--since=@{int(rec['t'])}"], _sleep_line))
    errors = _journal([f"--since=@{int(rec['t'])}"], lambda ln: bool(ABOUT_SLEEP.search(ln) and PROBLEM.search(ln)))
    if errors:
        return _decide(rec, "errors", "It woke up, but the kernel reported errors while going to sleep or waking.", errors)
    if slept < TOO_SOON:
        return _decide(rec, "early", f"It woke after only {slept:.0f} seconds, before the alarm: a key, the lid or a "
                                     "device woke it. Run the test again without touching it.")
    if slept > rec["seconds"] + TOO_LATE:
        return _decide(rec, "late", "It went to sleep and came back, but the timer did not wake it: a key, the lid or "
                                    "the power button did.", _journal([f"--since=@{int(rec['t'])}"], _sleep_line))
    return _decide(rec, "passed", f"It slept for {slept:.0f} seconds and woke by itself.")
