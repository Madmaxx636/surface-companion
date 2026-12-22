"""Every fix the service can apply, on Debian, Fedora and Arch: apply it, see that it then says it is applied, apply
it a second time (nothing should happen), undo it, and compare the computer with how it was before.

The computer is a pretend one (fake_machine.py), so this checks the app's own logic, not the hardware."""
import copy
import shutil

import pytest

import fake_machine
from surface_companion import fixes, sysfs
from surface_companion.device import detect as detect_device
from surface_companion.fixes import base
from surface_companion.pkg import planner
from surface_companion.pkg.distro import detect as detect_distro

# One or two of each kind of Surface; between them they are offered every fix there is.
MODELS = [("Surface Laptop 3", "intel"), ("Surface Book 2", "intel"), ("Surface Book 3", "intel"), ("Surface Pro", "intel"),
          ("Surface Pro 4", "intel"), ("Surface Pro 9", "intel"), ("Surface Pro 10", "intel"), ("Surface Go", "intel"),
          ("Surface Go 3", "intel"), ("Surface 3", "intel"), ("Surface Laptop 4", "amd"), ("Surface Laptop 4", "intel"),
          ("Surface Laptop Studio", "intel"), ("Surface Laptop Studio 2", "intel"), ("Surface Laptop", "intel")]

# A kernel module stays loaded until the next restart, so these still read as applied right after an undo.
STAYS_UNTIL_RESTART = {"gpe-lid-wake", "book-modules"}
# Left switched on after an undo: the distribution enables it anyway.
MAY_LEAVE_UNITS = {"thermald-config": {"thermald.service"}}


def _offered(monkeypatch, root, family, model, cpu, secure_boot):
    """A fresh pretend computer, and what the app says about it."""
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    fake_machine.build(root, family, model, cpu, secure_boot)
    machine = fake_machine.Machine(root, family, secure_boot)
    monkeypatch.setattr(sysfs, "ROOT", root)
    monkeypatch.setattr(sysfs, "run", machine.run)
    monkeypatch.setattr(sysfs, "have", fake_machine.has_tool(family))
    monkeypatch.setattr(planner, "_stream", lambda argv, log, env_extra=None, cwd=None: machine.run(argv).returncode)
    return machine, base.Ctx(detect_device(), detect_distro())


def _round_trip(fix, ctx, machine, root) -> list[str]:
    before = fake_machine.snapshot(root)
    units, settings = dict(machine.units), copy.deepcopy(machine.settings)
    log: list[str] = []
    if fix.choices:
        first = fix.choices(ctx)
        if first:
            ctx.options = {"choice": first[0]["id"], "limit": first[0]["id"]}
    try:
        base.run_fix(fix, ctx, log.append)
    except base.WaitingForUser:
        return []
    except Exception as e:  # noqa: BLE001
        return [f"applying failed: {e}"]
    problems = []
    if fix.detect(ctx) == "available":
        problems.append("applied, but still offered")
    if base.run_fix(fix, ctx, log.append):
        problems.append("applying twice did it all again")
    if not fix.revert:
        return problems
    try:
        fix.revert(ctx, log.append)
    except Exception as e:  # noqa: BLE001
        return problems + [f"undo failed: {e}"]
    if fix.id not in STAYS_UNTIL_RESTART and fix.applies(ctx) and fix.detect(ctx) != "available":
        problems.append(f"undone, but still says {fix.detect(ctx)}")
    problems += [f"undo left {d}" for d in fake_machine.differences(before, fake_machine.snapshot(root))]
    changed = {u for u, state in machine.units.items() if units.get(u, "disabled") != state}
    if changed - MAY_LEAVE_UNITS.get(fix.id, set()):
        problems.append(f"undo left services changed: {sorted(changed)}")
    machine.settings.pop(("amixer",), None) if machine.settings.get(("amixer",)) == "Enabled" else None
    machine.settings.pop(("rtc",), None) if machine.settings.get(("rtc",)) == "0" else None
    left = {k: v for k, v in machine.settings.items() if settings.get(k) != v}
    if left:
        problems.append(f"undo left settings changed: {left}")
    return problems


@pytest.mark.parametrize("family", ["debian", "fedora", "arch"])
def test_every_fix_applies_checks_and_undoes(family, tmp_path, monkeypatch):
    catalogue = {f.id: f for f in fixes.all_fixes()}
    done: set[str] = set()
    problems: list[str] = []
    for secure_boot in (False, True):
        for model, cpu in MODELS:
            root = tmp_path / "pc"
            _, ctx = _offered(monkeypatch, root, family, model, cpu, secure_boot)
            todo = [r["id"] for r in fixes.evaluate(ctx)
                    if r["status"] == "available" and r["applicable"] and r["scope"] == "system" and r["id"] not in done]
            problems += [f"{r['id']} on {model}: the check itself failed" for r in fixes.evaluate(ctx)
                         if r["status"] == "unknown"]
            for fid in todo:
                machine, ctx = _offered(monkeypatch, root, family, model, cpu, secure_boot)   # one fix at a time
                try:
                    found = _round_trip(catalogue[fid], ctx, machine, root)
                except Exception as e:  # noqa: BLE001
                    found = [f"{type(e).__name__}: {e}"]
                if secure_boot and any("lockdown" in p or "Secure Boot" in p for p in found):
                    continue                        # refusing under Secure Boot, with the reason, is right
                problems += [f"{fid} on {model}{' with Secure Boot' if secure_boot else ''}: {p}" for p in found]
                done.add(fid)
    assert not problems, "\n".join(problems)
    # so a change that stops a fix being offered here doesn't quietly stop it being tested
    assert len(done) >= {"debian": 45, "fedora": 40, "arch": 40}[family], sorted(done)
