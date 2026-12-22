"""Background auto-apply and repair of fixes.

The service applies, by itself, every fix that is recommended for this model plus any optional fix an administrator
asked to keep applied. It runs shortly after boot, once a day, and after every package update (the package manager
hooks start surface-companion-repair.service). If an update undid a fix this app applied, it is put back.

Rules:
- Advisories are never applied. Neither is a fix that conflicts with an applied one, or one whose state is unknown.
- Undoing a fix by hand marks it "declined": it is never applied again until someone applies it by hand.
- A fix that fails twice in a row is held and shown as failed instead of being retried forever.
- Fixes that need a restart are applied and flagged; the device is never restarted.

Per-user fixes (scope "user") are applied by the app itself at each login, for every user, with the same rules and a
per-user state file, so people who get an account later are covered too.
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from .. import sysfs
from .base import Ctx, WaitingForUser, run_fix

STATE_DIR = Path(os.environ.get("SC_STATE_DIR", "/var/lib/surface-companion"))
LOCK_PATH = Path(os.environ.get("SC_RUN_DIR", "/run/surface-companion")) / "fixes.lock"
MAX_FAILURES = 2
HISTORY_LEN = 100
# Package manager locks to wait for before applying anything (a fix may itself install a package).
PKG_LOCKS = ("/var/lib/dpkg/lock-frontend", "/var/lib/dpkg/lock", "/var/lib/rpm/.rpm.lock")
PACMAN_LOCK = "/var/lib/pacman/db.lck"

Log = Callable[[str], None]


def system_state_path() -> Path:
    return STATE_DIR / "autofix.json"


def user_state_path() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "surface-companion/autofix.json"


def _boot_id() -> str:
    return (sysfs.read("/proc/sys/kernel/random/boot_id", "") or "").strip()


def blank() -> dict:
    return {"enabled": True, "applied": [], "declined": [], "keep": [], "options": {}, "failures": {},
            "history": [], "restart": [], "restart_boot": "",
            "await_setup": False}    # a new install: change nothing until someone has been asked


def load(path: Path) -> dict:
    st = blank()
    try:
        data = json.loads(path.read_text())
        if isinstance(data, dict):
            st.update({k: v for k, v in data.items() if k in st and isinstance(v, type(st[k]))})
    except (OSError, ValueError):
        pass
    if st["restart"] and st["restart_boot"] != _boot_id():      # restarted since: nothing pending any more
        st["restart"], st["restart_boot"] = [], ""
    return st


def save(path: Path, st: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1))
        os.replace(tmp, path)
    except OSError:
        pass


def _add(lst: list, item) -> None:
    if item not in lst:
        lst.append(item)


def _drop(lst: list, item) -> None:
    while item in lst:
        lst.remove(item)


def _event(st: dict, fid: str, title: str, event: str, msg: str = "") -> dict:
    e = {"t": int(time.time()), "id": fid, "title": title, "event": event, "msg": msg}
    st["history"] = (st["history"] + [e])[-HISTORY_LEN:]
    return e


# ------------------------------------------------------------------ recording what people do by hand

def record_manual_apply(path: Path, fid: str, options: dict | None = None) -> None:
    st = load(path)
    _add(st["applied"], fid)
    _drop(st["declined"], fid)
    st["failures"].pop(fid, None)
    if options:
        st["options"][fid] = dict(options)
    save(path, st)


def record_waiting(path: Path, fid: str, title: str, msg: str) -> None:
    """Someone asked for this fix and it needs something from them first: not a failure, and no longer declined."""
    st = load(path)
    _drop(st["declined"], fid)
    st["failures"].pop(fid, None)
    _event(st, fid, title, "waiting", msg)
    save(path, st)


def record_manual_revert(path: Path, fid: str) -> None:
    st = load(path)
    _drop(st["applied"], fid)
    _drop(st["keep"], fid)
    _add(st["declined"], fid)
    st["options"].pop(fid, None)
    save(path, st)


def finish_setup(path: Path) -> None:
    st = load(path)
    st["await_setup"] = False
    save(path, st)


def set_enabled(path: Path, on: bool) -> None:
    st = load(path)
    st["enabled"] = bool(on)
    if on:
        st["await_setup"] = False
    save(path, st)


def set_keep(path: Path, fid: str, keep: bool) -> None:
    st = load(path)
    if keep:
        _add(st["keep"], fid)
        _drop(st["declined"], fid)
        st["failures"].pop(fid, None)
    else:
        _drop(st["keep"], fid)
    save(path, st)


def record_failure(path: Path, fid: str, title: str, msg: str) -> None:
    st = load(path)
    st["failures"][fid] = st["failures"].get(fid, 0) + 1
    _event(st, fid, title, "held" if held(fid, st) else "failed", msg)
    save(path, st)


def failed(path: Path) -> dict[str, str]:
    """{fix id: why} for fixes whose last attempt failed."""
    st = load(path)
    why = {e["id"]: e.get("msg", "") for e in st["history"] if e.get("event") in ("failed", "held")}
    return {fid: why.get(fid, "") for fid in st["failures"]}


def clear_failure(path: Path, fid: str) -> None:
    st = load(path)
    st["failures"].pop(fid, None)
    save(path, st)


# ------------------------------------------------------------------ deciding and running

def wanted(row: dict, st: dict) -> bool:
    """Should the background job have this fix in place?"""
    if row["level"] == "advisory" or not row["applicable"] or row["id"] in st["declined"]:
        return False
    return row["level"] == "recommended" or row["id"] in st["keep"]


def _default_choice(row: dict) -> str:
    """The choice a fix marks as its default (the CPU limit's wattage), when nobody has picked one."""
    return next((c["id"] for c in row["choices"] if c.get("default")), "")


def held(fid: str, st: dict) -> bool:
    return st["failures"].get(fid, 0) >= MAX_FAILURES


def plan(rows: list[dict], st: dict) -> list[tuple[dict, str]]:
    """[(row, "apply" | "repair")] for rows that need work now."""
    out = []
    for r in rows:
        if r["status"] != "available" or held(r["id"], st):
            continue
        if r["id"] in st["applied"]:
            out.append((r, "repair"))                     # we put it in place before; something undid it
        elif wanted(r, st):
            if r["choices"] and r["id"] not in st["options"] and len(r["choices"]) != 1 and not _default_choice(r):
                continue                                  # needs a person to pick (e.g. which camera)
            out.append((r, "apply"))
    return out


def run(ctx: Ctx, scope: str, path: Path, log: Log, evaluate=None, get=None, conflict_for=None,
        enabled: bool | None = None, keep_extra: tuple | list = ()) -> list[dict]:
    """Apply and repair fixes of one scope. Returns the events it recorded.

    `enabled` and `keep_extra` let the per-user run follow the system-wide switch and the administrator's picks."""
    from . import conflict_for as _cf, evaluate as _ev, get as _get
    evaluate, get, conflict_for = evaluate or _ev, get or _get, conflict_for or _cf
    st = load(path)
    if not (st["enabled"] if enabled is None else enabled) or st["await_setup"]:
        return []
    for k in keep_extra:
        if k not in st["declined"]:
            _add(st["keep"], k)
    events = []
    rows = [r for r in evaluate(ctx) if r["scope"] == scope]
    for row, kind in plan(rows, st):
        fid = row["id"]
        clash = conflict_for(fid, ctx)                    # an earlier fix in this run may now exclude this one
        if clash:
            continue
        opts = st["options"].get(fid) or ({"choice": row["choices"][0]["id"]} if len(row["choices"]) == 1 else {}) \
            or ({"choice": _default_choice(row)} if _default_choice(row) else {})
        ctx.options = dict(opts)
        log(f"{'Repairing' if kind == 'repair' else 'Applying'}: {row['title']}")
        try:
            run_fix(get(fid), ctx, log)
        except WaitingForUser as e:                       # not a failure: asks again on the next run, tells you once
            if not any(h["id"] == fid and h["event"] == "waiting" and h["msg"] == str(e) for h in st["history"][-5:]):
                events.append(_event(st, fid, row["title"], "waiting", str(e)))
            log(f"  waiting: {e}")
            continue
        except Exception as e:  # noqa: BLE001 - one failing fix must not stop the others
            st["failures"][fid] = st["failures"].get(fid, 0) + 1
            event = "held" if held(fid, st) else "failed"
            events.append(_event(st, fid, row["title"], event, str(e) or e.__class__.__name__))
            log(f"  failed: {e}")
            continue
        finally:
            ctx.options = {}
        st["failures"].pop(fid, None)
        _add(st["applied"], fid)
        if row["reboot"]:
            _add(st["restart"], fid)
            st["restart_boot"] = _boot_id()
        events.append(_event(st, fid, row["title"], "repaired" if kind == "repair" else "applied",
                             "Restart to finish." if row["reboot"] else ""))
    save(path, st)
    return events


def run_user(ctx: Ctx, log: Log, **kw) -> list[dict]:
    """Per-user fixes for whoever is logged in, following the system-wide switch and kept fixes."""
    sys_st = load(system_state_path())
    return run(ctx, "user", user_state_path(), log, enabled=sys_st["enabled"], keep_extra=sys_st["keep"], **kw)


def summary(path: Path, rows: list[dict] | None = None) -> dict:
    """What the app shows: on/off, history, pending restart, held fixes, and which optional fixes are kept."""
    st = load(path)
    return {"enabled": st["enabled"], "history": st["history"][-30:], "restart": st["restart"],
            "held": sorted(k for k in st["failures"] if held(k, st)), "keep": st["keep"],
            "declined": st["declined"], "applied": st["applied"]}


# ------------------------------------------------------------------ locking

@contextmanager
def lock(timeout: float = 600, waiting: Callable[[], None] | None = None):
    """One fix run at a time across the service and the repair job. `waiting` is called once if another holds it."""
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_PATH, "a") as fh:
        end = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if waiting:
                    waiting()
                    waiting = None
                if time.monotonic() > end:
                    raise RuntimeError("Another fix is being applied; try again in a moment") from None
                time.sleep(1)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def package_manager_busy() -> bool:
    if sysfs.p(PACMAN_LOCK).exists():
        return True
    for p in PKG_LOCKS:
        pp = sysfs.p(p)
        if not pp.exists():
            continue
        try:
            with open(pp, "r+") as fh:
                try:
                    fcntl.lockf(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.lockf(fh, fcntl.LOCK_UN)
                except OSError:
                    return True
        except OSError:
            continue
    return False


def wait_for_package_manager(timeout: float = 1800, poll: float = 5, sleep=time.sleep) -> bool:
    """The hooks fire while apt/pacman/dnf still hold their lock. Wait until it is free. False on timeout."""
    end = time.monotonic() + timeout
    while package_manager_busy():
        if time.monotonic() > end:
            return False
        sleep(poll)
    return True
