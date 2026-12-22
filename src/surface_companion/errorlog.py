"""The bug log: every error the app hits, one JSON line each, with personal details removed before it is written.

The window writes to ~/.local/state/surface-companion/errors.log, the background service and the update service to
/var/log/surface-companion/errors.log. Nothing is sent anywhere; the person copies or saves a report themselves.

record() never raises and never blocks for long: a full disk or a missing folder must not turn one problem into two.
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

from . import records

MAX_BYTES = 1_000_000
KEEP = 400                         # entries the viewer reads back
_lock = threading.Lock()
_seen: set[str] = set()            # error kinds already reported this run
on_new: Callable[[dict], None] | None = None     # the window sets this to hear about a first-time error


def path() -> Path:
    if os.environ.get("SC_LOG_DIR"):
        return Path(os.environ["SC_LOG_DIR"]) / "errors.log"
    if os.geteuid() == 0:
        return Path("/var/log/surface-companion/errors.log")
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "surface-companion/errors.log"


# ------------------------------------------------------------------ keeping personal details out

def _names() -> list[str]:
    names = set()
    for var in ("USER", "LOGNAME", "SUDO_USER"):
        if os.environ.get(var):
            names.add(os.environ[var])
    try:
        names.update(p.name for p in Path("/home").iterdir() if p.is_dir())
    except OSError:
        pass
    return sorted((n for n in names if len(n) > 2 and n not in ("root", "home", "user", "lost+found")), key=len, reverse=True)


# Names that are also everyday words in these logs. Someone whose user or computer is called one of them keeps the
# stricter rule, or "surface-dtx-daemon" would come out as "HOST-dtx-daemon".
_PLAIN_WORDS = {"surface", "linux", "ubuntu", "kubuntu", "fedora", "debian", "arch", "laptop", "book", "admin", "test"}


# Names that are also directories every log is full of: "dev" must not turn /dev/video0 into /USER/video0.
_PATH_WORDS = {"bin", "boot", "cpu", "dev", "drm", "etc", "gpu", "lib", "log", "media", "mnt", "net", "opt", "pci", "proc",
               "run", "sbin", "src", "srv", "sys", "tmp", "usb", "usr", "var"}


def _name_pattern(name: str) -> str:
    edge = r"[\w-]" if name.lower() in _PLAIN_WORDS else r"[\w/.]" if name.lower() in _PATH_WORDS else r"[A-Za-z0-9]"
    return rf"(?<!{edge}){re.escape(name)}(?!{edge})"


def scrub(text: str) -> str:
    """Home folders, user names and the computer's name replaced with placeholders, including inside joined-up text
    such as "run-media-NAME-USB.mount" or "pytest-of-NAME"."""
    text = re.sub(r"/home/[^/\s:'\"]+", "/home/USER", text)
    for n in _names():
        text = re.sub(_name_pattern(n), "USER", text)
    host = socket.gethostname()
    if host and len(host) > 2 and host != "localhost":
        text = re.sub(_name_pattern(host), "HOST", text)
    return text


# ------------------------------------------------------------------ writing

def _kind(source: str, message: str, tb: str) -> str:
    """The same bug repeating should not be a new notice each time: source + the last traceback line, numbers removed."""
    last = (tb.strip().splitlines() or [message])[-1]
    return source + "|" + re.sub(r"\d+", "#", last)[:160]


def record(source: str, message: str = "", exc: BaseException | None = None, level: str = "error") -> None:
    """Add one entry. `exc` (or the exception being handled) supplies the traceback."""
    try:
        exc = exc or sys.exc_info()[1]
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)) if exc else ""
        message = message or (f"{type(exc).__name__}: {exc}" if exc else "")
        entry = {"t": int(time.time()), "level": level, "source": source, "message": scrub(message)[:500],
                 "trace": scrub(tb)[-6000:]}
        kind = _kind(source, message, tb)
        with _lock:
            f = path()
            f.parent.mkdir(parents=True, exist_ok=True)
            if f.exists() and f.stat().st_size > MAX_BYTES:
                f.replace(f.with_suffix(".log.1"))
            with open(f, "a") as fh:
                fh.write(json.dumps(entry) + "\n")
            fresh = kind not in _seen
            _seen.add(kind)
        if fresh and level == "error" and on_new:
            on_new(entry)
    except Exception:  # noqa: BLE001, S110 - the log must never be the thing that fails
        pass


def install_hooks(source: str) -> None:
    """Catch what nothing else catches: errors in the main thread, in worker threads and in Qt callbacks."""
    old = sys.excepthook

    def hook(etype, value, tb):
        if not issubclass(etype, (KeyboardInterrupt, SystemExit)):
            record(source, exc=value)
        old(etype, value, tb)

    def thread_hook(args):
        if args.exc_value is not None and not issubclass(args.exc_type, SystemExit):
            record(f"{source} (thread {getattr(args.thread, 'name', '?')})", exc=args.exc_value)
        threading.__excepthook__(args)
    sys.excepthook = hook
    threading.excepthook = thread_hook


# ------------------------------------------------------------------ reading

def entries(file: Path | None = None, limit: int = KEEP) -> list[dict]:
    out = []
    try:
        lines = (file or path()).read_text(errors="replace").splitlines()[-limit:]
    except OSError:
        return []
    for ln in lines:
        try:
            e = json.loads(ln)
            if isinstance(e, dict) and records.stamp(e.get("t")):
                out.append({**e, **{k: str(e[k] or "") for k in ("level", "source", "message", "trace") if k in e}})
        except ValueError:
            continue
    return out


def render(items: list[dict]) -> str:
    """Plain text for the viewer, the clipboard and the saved report."""
    if not items:
        return "No errors have been recorded."
    blocks = []
    for e in sorted(items, key=lambda e: e["t"]):
        head = f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(e['t']))}  [{e.get('level', 'error')}] {e.get('source', '?')}: {e.get('message', '')}"
        blocks.append(head + ("\n" + e["trace"].rstrip() if e.get("trace") else ""))
    return "\n\n".join(blocks)


def clear() -> None:
    for f in (path(), path().with_suffix(".log.1")):
        try:
            f.unlink()
        except OSError:
            pass


def summary(items: list[dict] | None = None) -> dict:
    items = entries() if items is None else items
    errs = [e for e in items if e.get("level", "error") == "error"]
    return {"count": len(items), "errors": len(errs), "last": max((e["t"] for e in items), default=0)}
