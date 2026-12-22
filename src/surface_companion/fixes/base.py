"""Fix framework: every fix can be detected, applied and reverted, and only ever
touches files it created itself (marked with MARK)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable

from .. import sysfs
from ..device import Device
from ..pkg.distro import Distro

MARK = "# Managed by Surface Companion. Remove with the app (Fixes page) or delete this file.\n"
Log = Callable[[str], None]


class WaitingForUser(RuntimeError):
    """Not a failure: the fix can go ahead once the person has done something (restart and enrol a key, for one)."""


WAITING_PREFIX = "Waiting for you: "      # how a job's result says so to the window, which only gets a line of text


@dataclass
class Ctx:
    dev: Device
    distro: Distro
    options: dict = field(default_factory=dict)      # what the user picked for a fix that offers choices


@dataclass
class Fix:
    id: str
    title: str
    summary: str
    category: str
    source: str                                  # URL of the linux-surface page it comes from
    level: str                                   # recommended | optional | advisory
    applies: Callable[[Ctx], bool]
    detect: Callable[[Ctx], str]                 # applied | available | not-needed
    apply: Callable[[Ctx, Log], None] | None = None
    revert: Callable[[Ctx, Log], None] | None = None
    scope: str = "system"                        # system (daemon) | user (UI process)
    reboot: bool = False
    steps: str = ""                              # advisory text / manual steps
    recommend: Callable[[Ctx], bool] | None = None   # promote optional -> recommended when true
    note: Callable[[Ctx], str] | None = None         # extra, situation-specific line shown with the fix
    conflicts: tuple[str, ...] = ()                  # ids of fixes that cannot be applied together with this one
    choices: Callable[[Ctx], list[dict]] | None = None   # [{"id", "label"}] the user must pick from before applying
    undo_hint: Callable[[Ctx], str] | None = None    # what to tell someone blocked by this fix, when "undo it" won't do
    confirm: Callable[[Ctx], bool] | None = None     # a stronger verify() than "detect no longer says available"
    preview: Callable[[Ctx], list[str]] | None = None   # exact changes, for a dry run

    # Every fix answers to check(), apply(), verify() and revert().
    def check(self, ctx: Ctx) -> bool:
        """True when there is nothing to do: already in place, or not needed here."""
        return self.detect(ctx) != "available"

    def verify(self, ctx: Ctx) -> bool:
        """Did apply() take?"""
        return self.confirm(ctx) if self.confirm else self.check(ctx)


def run_fix(fix, ctx: Ctx, log: Log) -> bool:
    """Apply a fix the only way the app does: not at all if it is already in place, and checked afterwards.
    Returns False when there was nothing to do."""
    checks = isinstance(fix, Fix)
    if checks and fix.check(ctx):
        log(f"{fix.title}: already in place, nothing to do")
        return False
    fix.apply(ctx, log)
    if checks and not fix.verify(ctx):
        raise RuntimeError("It ran without an error, but checking afterwards shows it is not in place")
    return True


def is_managed(path: str) -> bool:
    t = sysfs.read(path)
    return t is not None and MARK.strip() in t


def write_managed(path: str, body: str, mode: int = 0o644) -> None:
    pp = sysfs.p(path)
    if pp.exists() and not is_managed(path):
        raise RuntimeError(f"{path} already exists and was not created by this app; not overwriting it")
    pp.parent.mkdir(parents=True, exist_ok=True)
    if body.startswith("#!"):                    # a script's shebang has to be its very first line
        first, _, rest = body.partition("\n")
        pp.write_text(first + "\n" + MARK + rest)
    else:
        pp.write_text(MARK + body)
    os.chmod(pp, mode)


def remove_managed(path: str) -> None:
    if sysfs.p(path).exists() and is_managed(path):
        sysfs.p(path).unlink()


def sh(argv: list[str], log: Log, timeout: float = 300) -> None:
    log("$ " + " ".join(argv))
    r = sysfs.run(argv, timeout=timeout)
    for ln in (r.stdout + r.stderr).splitlines():
        log(ln)
    if r.returncode:
        lines = [x.strip() for x in (r.stderr + "\n" + r.stdout).splitlines() if x.strip()]
        why = next((x for x in reversed(lines) if x.startswith(("E:", "error:", "Error:"))), lines[-1] if lines else "")
        raise RuntimeError(f"{argv[0]} failed ({r.returncode})" + (f": {why[:200]}" if why else ""))
