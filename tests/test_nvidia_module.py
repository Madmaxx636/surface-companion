import subprocess

from conftest import put

from surface_companion import sysfs
from surface_companion.device import Device
from surface_companion.fixes import baseset, dgpu, models, steam
from surface_companion.fixes.base import Ctx
from surface_companion.pkg import distro as dist

GPU = "/sys/bus/pci/devices/0000:01:00.0"


def ctx(model="Surface Book 2"):
    return Ctx(Device(vendor="Microsoft Corporation", model=model, family="book", surface_kernel=True, is_surface=True),
               dist.Distro(id="ubuntu", family="debian"))


def gpu(root, device_id):
    for name, value in (("vendor", "0x10de"), ("class", "0x030200"), ("device", device_id)):
        put(root, f"{GPU}/{name}", value)
    put(root, "/sys/module/nvidia/initstate", "live")


def test_runtime_d3_never_on_pascal(root, monkeypatch):
    monkeypatch.setattr(models, "module_present", lambda n: True)
    gpu(root, "0x1c8d")
    assert not dgpu.pm_applies(ctx("Surface Book 2")) and not dgpu.pm_applies(ctx("Surface Book 3"))
    gpu(root, "0x2191")
    assert dgpu.pm_applies(ctx("Surface Book 3"))


def test_steam_entry_keeps_the_real_exec_line():
    out = steam.offload_entry("[Desktop Entry]\nExec=/usr/games/steam %U\n[Desktop Action Store]\nExec=steam steam://store\n")
    assert out.count("Exec=env __NV_PRIME_RENDER_OFFLOAD=1 __GLX_VENDOR_LIBRARY_NAME=nvidia "
                     "__VK_LAYER_NV_optimus=NVIDIA_only ") == 2
    assert "NVIDIA_only /usr/games/steam %U" in out


def test_steam_offload_needs_the_loaded_driver(root):
    put(root, steam.SOURCE, "[Desktop Entry]\nExec=/usr/games/steam %U\n")
    assert not steam.system_applies(ctx())
    gpu(root, "0x1c8d")
    assert steam.system_applies(ctx()) and steam.system_detect(ctx()) == "available"
    steam.system_apply(ctx(), lambda s: None)
    assert steam.system_detect(ctx()) == "applied"


def test_broken_driver_reports_the_kernel_driver(root, monkeypatch):
    gpu(root, "0x1c8d")
    monkeypatch.setattr(sysfs, "have", lambda c: True)

    def run(argv, **k):
        if argv[0] == "nvidia-smi":
            return subprocess.CompletedProcess(argv, 6, "No devices were found\n", "")
        return subprocess.CompletedProcess(argv, 0, "\tKernel driver in use: nouveau\n", "")
    monkeypatch.setattr(sysfs, "run", run)
    assert "No devices were found" in steam.check_driver() and "nouveau" in steam.check_driver()


def test_book_modules_are_checked_by_name(root):
    assert baseset.book_applies(ctx()) and baseset.book_detect(ctx()) == "available"
    for m in baseset.BOOK_MODULES:
        put(root, f"/sys/module/{m}/initstate", "live")
    assert baseset.book_detect(ctx()) == "applied"


def _why_run(monkeypatch, log="", modinfo_rc=0, dkms=""):
    monkeypatch.setattr(sysfs, "have", lambda c: True)

    def run(argv, **k):
        if argv[0] == "journalctl":
            return subprocess.CompletedProcess(argv, 0, log, "")
        if argv[0] == "modinfo":
            return subprocess.CompletedProcess(argv, modinfo_rc, "", "")
        if argv[0] == "dkms":
            return subprocess.CompletedProcess(argv, 0, dkms, "")
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(sysfs, "run", run)


def test_driver_check_names_secure_boot_when_the_module_is_rejected(monkeypatch):
    _why_run(monkeypatch, log="kernel: Loading of unsigned module is rejected\nnvidia: Key was rejected by service\n")
    assert "Secure Boot" in steam._why("")


def test_driver_check_names_a_missing_module_and_a_failed_dkms_build(monkeypatch):
    import os
    rel = os.uname().release
    _why_run(monkeypatch, modinfo_rc=1)
    assert "isn't built for kernel" in steam._why("")
    _why_run(monkeypatch, modinfo_rc=1, dkms=f"nvidia/580.126, {rel}, x86_64: built\n")
    assert "build" in steam._why("") and "didn't finish" in steam._why("")


def test_driver_check_says_restart_for_a_version_mismatch(monkeypatch):
    _why_run(monkeypatch)
    assert "Restart" in steam._why("Failed to initialize NVML: Driver/library version mismatch")


def test_driver_check_explains_a_loaded_module_with_nothing_bound(monkeypatch, root):
    _why_run(monkeypatch, log="NVRM: GPU 0000:02:00.0 is already bound to nouveau\n")
    put(root, "/proc/modules", "nvidia 1 0 - Live 0x0\n")
    out = steam._why("No devices found.", True)
    assert "nothing is using the GPU" in out and "Look for the GPU again" in out and "NVRM" in out
