"""A plain-text record of everything the app changed or tried to change."""
from __future__ import annotations

import os
import time
from pathlib import Path

MAX_BYTES = 1_000_000


def path() -> Path:
    if os.environ.get("SC_LOG_DIR"):
        return Path(os.environ["SC_LOG_DIR"]) / "actions.log"
    if os.geteuid() == 0:
        return Path("/var/log/surface-companion/actions.log")
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "surface-companion/actions.log"


def record(line: str) -> None:
    """Never fails: a full disk must not stop the change being made."""
    try:
        f = path()
        f.parent.mkdir(parents=True, exist_ok=True)
        if f.exists() and f.stat().st_size > MAX_BYTES:
            f.replace(f.with_suffix(".log.1"))
        with open(f, "a") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line.replace("\n", "\n    ") + "\n")
    except OSError:
        pass
