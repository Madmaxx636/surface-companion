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


def test_old_kernels_are_everything_but_running_chosen_and_newest_two_of_each_kind(root):
    _boot(root, "7.2.15-1-surface", "7.3.3-1-surface", "7.3.9-1-surface", "7.3.9-2-surface",
          "7.0.0-38-generic", "7.0.0-43-generic", "7.0.0-48-generic")
    put(root, "proc/sys/kernel/osrelease", "7.3.9-2-surface\n")
    assert kernels.removable() == ["7.0.0-38-generic", "7.2.15-1-surface", "7.3.3-1-surface"]


def test_the_running_kernel_is_never_removable(root):
    _boot(root, "7.2.15-1-surface", "7.3.3-1-surface", "7.3.9-1-surface", "7.3.9-2-surface")
    put(root, "proc/sys/kernel/osrelease", "7.2.15-1-surface\n")
    assert "7.2.15-1-surface" not in kernels.removable()


def _apt(root, monkeypatch, plan="", installed=("linux-image-7.2.15-1-surface", "linux-headers-7.2.15-1-surface",
                                                 "linux-image-surface")):
    _boot(root, "7.2.15-1-surface", "7.3.3-1-surface", "7.3.9-1-surface", "7.3.9-2-surface")
    put(root, "proc/sys/kernel/osrelease", "7.3.9-2-surface\n")
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        out = ""
        if argv[0] == "dpkg-query":
            out = "".join(f"{n} install ok installed\n" for n in installed)
        elif argv[:2] == ["apt-get", "-s"]:
            out = plan
        return SimpleNamespace(returncode=0, stdout=out, stderr="")
    monkeypatch.setattr(sysfs, "have", lambda n: True)
    monkeypatch.setattr(sysfs, "run", run)
    return calls


def test_remove_purges_only_that_kernels_packages(root, monkeypatch):
    calls = _apt(root, monkeypatch, plan="Remv linux-image-7.2.15-1-surface [7.2.15-1]\nRemv linux-headers-7.2.15-1-surface [x]\n")
    kernels.remove(["7.2.15-1-surface"], lambda _: None)
    assert ["apt-get", "-y", "purge", "linux-headers-7.2.15-1-surface", "linux-image-7.2.15-1-surface"] in calls


def test_remove_refuses_kernels_that_must_stay(root, monkeypatch):
    calls = _apt(root, monkeypatch)
    for bad in ("7.3.9-2-surface", "7.3.9-1-surface"):
        with pytest.raises(ValueError):
            kernels.remove([bad], lambda _: None)
    assert not any(c[:3] == ["apt-get", "-y", "purge"] for c in calls)


def test_remove_stops_when_other_packages_would_go_too(root, monkeypatch):
    calls = _apt(root, monkeypatch, plan="Remv linux-image-7.2.15-1-surface [x]\nRemv linux-image-surface [x]\n")
    with pytest.raises(RuntimeError):
        kernels.remove(["7.2.15-1-surface"], lambda _: None)
    assert not any(c[:3] == ["apt-get", "-y", "purge"] for c in calls)


def test_state_says_which_kernel_starts_next(root):
    _boot(root, "7.3.9-1-surface", "7.3.9-2-surface")
    put(root, "proc/sys/kernel/osrelease", "7.3.9-1-surface\n")
    assert kernels.state()["boots"] == "7.3.9-2-surface"          # installed after the last restart
    put(root, "proc/sys/kernel/osrelease", "7.3.9-2-surface\n")
    assert kernels.state()["boots"] == "7.3.9-2-surface"
