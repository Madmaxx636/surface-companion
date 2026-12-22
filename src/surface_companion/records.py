"""Small records of things that went wrong (or were tested), kept so a diagnostic report can show them later, after
the moment has passed: the GPU that did not come back, the sleep test that never woke."""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import sysfs


def state_dir() -> Path:
    return Path(os.environ.get("SC_STATE_DIR", "/var/lib/surface-companion"))


def boot_id() -> str:
    """Changes at every start-up."""
    return (sysfs.read("/proc/sys/kernel/random/boot_id", "") or "").strip()


def number(v, low: float = -1e12, high: float = 1e12) -> bool:
    """A real, finite number (not True or False): what a saved file must hold where a time or a size goes."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and low <= v <= high


def stamp(v) -> bool:
    """A time that can be shown as a date."""
    return number(v, 0, 4e9)


def save(name: str, data: dict) -> None:
    """Write one record. Never raises: a record that cannot be written must not break the thing it records."""
    try:
        path = state_dir() / name
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        pass


def load(name: str) -> dict | None:
    try:
        data = json.loads((state_dir() / name).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None
