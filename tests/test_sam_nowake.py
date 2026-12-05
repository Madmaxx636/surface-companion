"""Prevent battery/charger wakeups during sleep (Surface Aggregator serial hub wake off)."""
import subprocess

import pytest

from conftest import put
from surface_companion import device, fixes, sysfs
from surface_companion.fixes import auto, catalog
from surface_companion.fixes.base import MARK, Ctx
from surface_companion.pkg import distro as dist

RULE = "etc/udev/rules.d/99-surface-sam-nowake.rules"


def ctx(model="Surface Laptop 3", family="laptop"):
    return Ctx(device.Device(vendor="Microsoft Corporation", model=model, family=family, cpu_vendor="intel",
                             is_surface=True), dist.Distro(id="ubuntu", family="debian"))


def sam(root, name="serial0-0", wake="enabled"):
    """A SAM serdev bound to surface_serial_hub: the device, its driver link and the driver dir entry."""
    dev = root / f"sys/devices/pci0000:00/dw-apb-uart.3/serial0/{name}"
    (dev / "power").mkdir(parents=True, exist_ok=True)
    (dev / "power/wakeup").write_text(wake)
    drv = root / "sys/bus/serial/drivers/surface_serial_hub"
    drv.mkdir(parents=True, exist_ok=True)
    for f in ("bind", "unbind", "uevent"):
        (drv / f).write_text("")
    (drv / name).symlink_to(dev)
    (root / "sys/bus/serial/devices").mkdir(parents=True, exist_ok=True)
    (root / f"sys/bus/serial/devices/{name}").symlink_to(dev)
    (dev / "driver").symlink_to(drv)
    return dev / "power/wakeup"


@pytest.fixture
def calls(monkeypatch):
    seen = []
    monkeypatch.setattr(catalog, "sh", lambda argv, log, timeout=300: seen.append(list(argv)))
    monkeypatch.setattr(sysfs, "run", lambda argv, timeout=10, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    return seen


def rows(c):
    return {r["id"]: r for r in fixes.evaluate(c)}


def test_offered_only_with_a_device_bound_to_the_driver_and_never_automatically(root, calls):
    assert "sam-nowake" not in rows(ctx("Surface Pro 5", "pro"))                                # no SAM serdev
    sam(root)
    r = rows(ctx())["sam-nowake"]
    assert r["level"] == "optional" and r["status"] == "available"
    assert r["summary"].startswith("Stops battery and charger updates from waking the device during sleep. Keyboard "
                                   "and touchpad won't wake it either; opening the lid and the power button still will.")
    assert "sam-nowake" not in {x["id"] for x, _ in auto.plan(fixes.evaluate(ctx()), auto.blank())}


def test_apply_writes_the_driver_matched_rule_turns_wake_off_now_and_reloads_udev(root, calls):
    wake = sam(root, name="serial1-0")                                                          # not serial0-0
    catalog._sam_nowake_apply(ctx(), lambda l: None)
    assert (root / RULE).read_text() == MARK + (
        'ACTION=="add|bind", SUBSYSTEM=="serial", DRIVER=="surface_serial_hub", ATTR{power/wakeup}="disabled"\n')
    assert wake.read_text() == "disabled" and calls == [["udevadm", "control", "--reload"]]
    r = rows(ctx())["sam-nowake"]
    assert r["status"] == "applied" and "kept off at boot by /etc/udev/rules.d/99-surface-sam-nowake.rules" in r["note"]


def test_revert_removes_the_rule_turns_wake_on_and_reloads(root, calls):
    wake = sam(root)
    catalog._sam_nowake_apply(ctx(), lambda l: None)
    catalog._sam_nowake_revert(ctx(), lambda l: None)
    assert not (root / RULE).exists() and wake.read_text() == "enabled"
    assert calls[-1] == ["udevadm", "control", "--reload"]
    assert rows(ctx())["sam-nowake"]["status"] == "available"


def test_mismatches_are_shown(root, calls):
    wake = sam(root)
    catalog._sam_nowake_apply(ctx(), lambda l: None)
    wake.write_text("enabled")                                                                  # rule there, live on
    r = rows(ctx())["sam-nowake"]
    assert r["status"] == "available" and r["note"].startswith("Mismatch:") and "on right now" in r["note"]
    (root / RULE).unlink()
    wake.write_text("disabled")                                                                 # live off, no rule
    r = rows(ctx())["sam-nowake"]
    assert r["status"] == "available" and "no udev rule keeps it off" in r["note"]


def test_a_rule_you_wrote_counts_and_is_never_removed(root, calls):
    wake = sam(root, wake="disabled")
    put(root, "/etc/udev/rules.d/50-surface-ssam-nowake.rules",
        'ACTION=="add", SUBSYSTEM=="serial", KERNEL=="serial0-0", ATTR{power/wakeup}="disabled"\n')
    r = rows(ctx())["sam-nowake"]
    assert r["status"] == "applied" and "50-surface-ssam-nowake.rules" in r["note"]
    put(root, "/etc/udev/rules.d/60-other.rules", 'SUBSYSTEM=="serial", KERNEL=="serial9-0", ATTR{power/wakeup}="disabled"\n')
    assert catalog._sam_rule_files() == ["/etc/udev/rules.d/50-surface-ssam-nowake.rules"]   # other devices don't count
    put(root, "/" + RULE, "# my own\n")
    with pytest.raises(RuntimeError, match="already exists"):
        catalog._sam_nowake_apply(ctx(), lambda l: None)
    with pytest.raises(RuntimeError, match="wasn't written by this app"):
        catalog._sam_nowake_revert(ctx(), lambda l: None)
    assert (root / RULE).read_text() == "# my own\n" and wake.read_text() == "disabled"


def test_failed_live_write_rolls_back_the_rule(root, calls, monkeypatch):
    sam(root)

    def boom(path, value):
        raise OSError("Permission denied")
    monkeypatch.setattr(sysfs, "write", boom)
    with pytest.raises(OSError):
        catalog._sam_nowake_apply(ctx(), lambda l: None)
    assert not (root / RULE).exists()


def test_keyboard_wake_is_optional_now_and_the_two_fixes_exclude_each_other(root, calls):
    sam(root)
    r = rows(ctx())
    assert r["kbd-wake-sam"]["level"] == "optional"                                             # no longer auto-applied
    assert "kbd-wake-sam" not in {x["id"] for x, _ in auto.plan(fixes.evaluate(ctx()), auto.blank())}
    catalog._sam_nowake_apply(ctx(), lambda l: None)
    assert rows(ctx())["kbd-wake-sam"]["status"] == "conflict"
    st = auto.blank()
    st["applied"] = ["kbd-wake-sam"]                                                            # applied by an older version
    assert "kbd-wake-sam" not in {x["id"] for x, _ in auto.plan(fixes.evaluate(ctx()), st)}    # never repaired back on
    catalog._sam_nowake_revert(ctx(), lambda l: None)
    catalog._kbd_sam_apply(ctx(), lambda l: None)                                               # keyboard wake on, by its rule
    assert rows(ctx())["sam-nowake"]["status"] == "available"                                   # still offered: it replaces it
    catalog._sam_nowake_apply(ctx(), lambda l: None)
    assert not (root / "etc/udev/rules.d/50-surface-companion-kbd-wake.rules").exists()
    assert rows(ctx())["kbd-wake-sam"]["status"] == "conflict"


def test_keyboard_fix_states_the_trade_off(root, calls):
    sam(root)
    assert "Battery and charger updates come through the same device" in rows(ctx())["kbd-wake-sam"]["summary"]


def test_conflict_names_your_rule_file_instead_of_saying_undo(root, calls):
    sam(root, wake="disabled")
    put(root, "/etc/udev/rules.d/50-surface-ssam-nowake.rules",
        'ACTION=="add", SUBSYSTEM=="serial", KERNEL=="serial0-0", ATTR{power/wakeup}="disabled"\n')
    note = rows(ctx())["kbd-wake-sam"]["note"]
    assert "50-surface-ssam-nowake.rules, which this app didn't write" in note and "Undo that one first" not in note
    (root / "etc/udev/rules.d/50-surface-ssam-nowake.rules").unlink()
    catalog._sam_nowake_apply(ctx(), lambda l: None)                                            # now ours
    assert rows(ctx())["kbd-wake-sam"]["note"].endswith("which is applied. Undo that one first.")


def test_a_broken_hint_falls_back_to_the_plain_message(root, calls, monkeypatch):
    sam(root)
    catalog._sam_nowake_apply(ctx(), lambda l: None)
    real = fixes.all_fixes

    def patched():
        out = real()
        for f in out:
            if f.id == "sam-nowake":
                f.undo_hint = lambda c: 1 / 0
        return out
    monkeypatch.setattr(fixes, "all_fixes", patched)
    assert rows(ctx())["kbd-wake-sam"]["note"].endswith("Undo that one first.")
