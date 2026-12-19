from types import SimpleNamespace

import pytest

from conftest import put
from surface_companion import kernels, sysfs
from surface_companion.fixes import base


def _boot(root, *rels):
    for r in rels:
        put(root, f"boot/vmlinuz-{r}", "k")
        put(root, f"boot/initrd.img-{r}", "i")


@pytest.fixture
def grub(root, monkeypatch):
    put(root, "etc/grub.d/10_linux", 'x GRUB_TOP_LEVEL y')
    (root / "etc/default/grub.d").mkdir(parents=True)
    calls = []
    monkeypatch.setattr(sysfs, "have", lambda n: n == "update-grub")
    monkeypatch.setattr(sysfs, "run", lambda argv, **kw: (calls.append(argv), SimpleNamespace(returncode=0, stdout="", stderr=""))[1])
    return calls


def test_kernels_are_listed_in_version_order_and_leftovers_ignored(root):
    _boot(root, "7.3.9-1-surface", "7.3.10-1-surface", "7.3.9-2-surface")
    put(root, "boot/vmlinuz-7.9.9-surface", "k")           # no initrd: cannot start
    put(root, "boot/vmlinuz-7.3.3.old", "k")
    assert kernels.installed() == ["7.3.9-1-surface", "7.3.9-2-surface", "7.3.10-1-surface"]


def test_state_names_the_previous_kernel(root):
    _boot(root, "7.3.9-1-surface", "7.3.9-2-surface", "7.0.0-48-generic")
    put(root, "proc/sys/kernel/osrelease", "7.3.9-2-surface\n")
    s = kernels.state()
    assert s["previous"] == "7.3.9-1-surface" and s["newest"] == "7.3.9-2-surface" and s["running"] == "7.3.9-2-surface"
    assert [k["release"] for k in s["kernels"]][0] == "7.3.9-2-surface"


def test_pin_writes_the_setting_and_rebuilds_the_menu(root, grub):
    _boot(root, "7.3.9-1-surface", "7.3.9-2-surface")
    logs = []
    kernels.pin("7.3.9-1-surface", logs.append)
    assert kernels.pinned() == "7.3.9-1-surface"
    assert ["update-grub"] in grub
    kernels.unpin(logs.append)
    assert kernels.pinned() == "" and not sysfs.p(kernels.PIN_FILE).exists()


def test_pin_refuses_kernels_that_are_not_installed_or_odd_names(root, grub):
    _boot(root, "7.3.9-1-surface")
    for bad in ("7.4.0-surface", "../etc/passwd", '7.3.9-1-surface"; rm', ""):
        with pytest.raises(ValueError):
            kernels.pin(bad, lambda _: None)


def test_pin_does_not_overwrite_a_file_it_did_not_write(root, grub):
    _boot(root, "7.3.9-1-surface")
    put(root, kernels.PIN_FILE.lstrip("/"), "GRUB_TOP_LEVEL=/boot/mine\n")
    with pytest.raises(RuntimeError):
        kernels.pin("7.3.9-1-surface", lambda _: None)


def test_a_failed_menu_rebuild_removes_the_pin(root, monkeypatch, grub):
    _boot(root, "7.3.9-1-surface")
    monkeypatch.setattr(sysfs, "run", lambda argv, **kw: SimpleNamespace(returncode=1, stdout="", stderr="E: boom"))
    with pytest.raises(RuntimeError):
        kernels.pin("7.3.9-1-surface", lambda _: None)
    assert kernels.pinned() == ""


def test_pin_needs_grub(root, monkeypatch):
    _boot(root, "7.3.9-1-surface")
    monkeypatch.setattr(sysfs, "have", lambda n: False)
    with pytest.raises(RuntimeError):
        kernels.pin("7.3.9-1-surface", lambda _: None)
