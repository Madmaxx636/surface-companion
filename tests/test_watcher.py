from conftest import put

from surface_companion import watcher

SLOT = "0000:00:1c.0"
DOWN = f"pcieport {SLOT}: pciehp: Slot(8): Link Down"


def watch(clock):
    seen = []
    return watcher.Watch(SLOT, seen.append, now=lambda: clock["t"]), seen


def test_link_down_on_the_gpu_slot_and_a_fallen_gpu_warn_once_a_minute():
    clock = {"t": 1000.0}
    w, seen = watch(clock)
    assert w.line(DOWN) and not w.line(DOWN)
    clock["t"] += 120
    assert w.line("NVRM: Xid (PCI:0000:02:00): 79, pid=1, GPU has fallen off the bus.")
    assert len(seen) == 2


def test_other_ports_and_deliberate_detaching_are_not_faults():
    clock = {"t": 1000.0}
    w, seen = watch(clock)
    assert not w.line("pcieport 0000:00:1d.0: pciehp: Slot(9): Card not present")
    w.line("detach requested", watcher.DTX_UNIT)
    clock["t"] += 10
    assert not w.line(f"pcieport {SLOT}: pciehp: Slot(8): Card not present") and seen == []


def test_slot_is_remembered_after_the_gpu_has_gone(root):
    put(root, watcher.SLOT_FILE, SLOT + "\n")
    assert watcher.gpu_slot() == SLOT
