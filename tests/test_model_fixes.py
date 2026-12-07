"""Part C: per-model fixes and advisories from the linux-surface device pages."""
import subprocess

import pytest

from conftest import put
from surface_companion import device, fixes, sysfs
from surface_companion.fixes import auto, bootloader, catalog, models
from surface_companion.fixes.base import MARK, Ctx, is_managed
from surface_companion.pkg import distro as dist


def ctx(model="Surface Pro 9", cpu="intel", sku=""):
    return Ctx(device.Device(vendor="Microsoft Corporation", model=model, sku=sku, cpu_vendor=cpu, is_surface=True,
                             family="pro"), dist.Distro(id="ubuntu", family="debian", initramfs="initramfs-tools"))


class Runner:
    def __init__(self, monkeypatch, out=None, tools=("update-grub",), modules=()):
        self.calls, self.out = [], out or {}
        monkeypatch.setattr(sysfs, "have", lambda c: c in tools)

        def run(argv, timeout=10, **kw):
            self.calls.append(list(argv))
            if argv[:3] == ["modinfo", "-F", "name"]:
                ok = argv[3] in modules
                return subprocess.CompletedProcess(argv, 0 if ok else 1, argv[3] if ok else "", "")
            return subprocess.CompletedProcess(argv, 0, self.out.get(argv[0], ""), "")
        monkeypatch.setattr(sysfs, "run", run)
        sh = lambda argv, log, timeout=300: self.calls.append(list(argv))   # noqa: E731
        for mod in (models, bootloader):
            monkeypatch.setattr(mod, "sh", sh)


def rows(c):
    return {r["id"]: r for r in fixes.evaluate(c)}


def grub(root):
    (root / "etc/default/grub.d").mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- kernel arguments

def test_gpe_storm_is_offered_on_sp9_and_sl6_and_recommended_only_when_the_flood_shows(root, monkeypatch):
    grub(root)
    Runner(monkeypatch, {"dmesg": "ACPI Error: No handler or method for GPE 74, disabling event\n" * 3})
    r = rows(ctx())["gpe-storm"]
    assert r["level"] == "optional" and r["reboot"] and "Untested on hardware" in r["summary"]
    Runner(monkeypatch, {"dmesg": "ACPI Error: No handler or method for GPE 7A, disabling event\n" * 40})
    assert rows(ctx())["gpe-storm"]["level"] == "recommended"
    assert rows(ctx("Surface Laptop 6 for Business"))["gpe-storm"]["level"] == "recommended"
    assert "gpe-storm" not in rows(ctx("Surface Laptop 3"))


def test_kernel_argument_fixes_add_and_remove_through_the_bootloader(root, monkeypatch):
    grub(root)
    r = Runner(monkeypatch)
    c = ctx("Surface Pro 10")
    f = fixes.get("sp10-psr2")
    assert rows(c)["sp10-psr2"]["status"] == "available"
    f.apply(c, lambda l: None)
    assert "i915.enable_psr2_sel_fetch=0" in (root / "etc/default/grub.d/50-surface-companion.cfg").read_text()
    assert ["update-grub"] in r.calls and rows(c)["sp10-psr2"]["status"] == "applied"
    f.revert(c, lambda l: None)
    assert not (root / "etc/default/grub.d/50-surface-companion.cfg").exists()


@pytest.mark.parametrize("fid,model,cpu,arg", [
    ("sl4-guc", "Surface Laptop 4", "intel", "i915.enable_guc=3"),
    ("surface3-audio", "Surface 3", "intel", "snd_intel_dspcfg.dsp_driver=2"),
])
def test_more_kernel_argument_fixes_are_model_gated(root, monkeypatch, fid, model, cpu, arg):
    grub(root)
    Runner(monkeypatch)
    assert rows(ctx(model, cpu))[fid]["level"] == "optional"
    assert fid not in rows(ctx("Surface Pro 7"))
    put(root, "/proc/cmdline", f"quiet {arg}")
    assert rows(ctx(model, cpu))[fid]["status"] == "applied"
    assert "sl4-guc" not in rows(ctx("Surface Laptop 4", "amd"))


def test_no_kernel_argument_fix_without_a_supported_bootloader(root, monkeypatch):
    Runner(monkeypatch, tools=())
    assert not {"gpe-storm", "sp10-psr2"} & set(rows(ctx()))


# ---------------------------------------------------------------- managed files

def test_sp9_hibernate_and_touch_calibration_files(root, monkeypatch):
    r = Runner(monkeypatch, tools=("iptsd",))
    monkeypatch.setattr(models.hwpen, "restart_service", lambda: r.calls.append(["restart-iptsd"]))
    c = ctx()
    fixes.get("sp9-hibernate").apply(c, lambda l: None)
    assert (root / "etc/systemd/sleep.conf.d/50-surface-companion-hibernate.conf").read_text() == \
        MARK + "[Sleep]\nHibernateMode=reboot\n"
    fixes.get("sp9-touch-calibration").apply(c, lambda l: None)
    cal = (root / "etc/iptsd.d/91-surface-companion-calibration.conf").read_text()
    assert "ActivationThreshold = 24" in cal and "DeactivationThreshold = 20" in cal and "OrientationThresholdMax = 5" in cal
    assert r.calls[-1] == ["restart-iptsd"]
    assert rows(c)["sp9-touch-calibration"]["status"] == "applied"
    fixes.get("sp9-touch-calibration").revert(c, lambda l: None)
    assert not (root / "etc/iptsd.d/91-surface-companion-calibration.conf").exists()


def test_a_file_you_wrote_counts_as_applied_and_is_never_touched(root, monkeypatch):
    Runner(monkeypatch)
    put(root, "/etc/systemd/sleep.conf.d/50-surface-companion-hibernate.conf", "[Sleep]\nHibernateMode=shutdown\n")
    c = ctx()
    assert rows(c)["sp9-hibernate"]["status"] == "applied"
    fixes.get("sp9-hibernate").apply(c, lambda l: None)
    with pytest.raises(RuntimeError, match="not made by this app"):
        fixes.get("sp9-hibernate").revert(c, lambda l: None)
    assert "shutdown" in (root / "etc/systemd/sleep.conf.d/50-surface-companion-hibernate.conf").read_text()


def test_pro5_sysctl_applies_now_and_undo_restores_the_defaults(root, monkeypatch):
    r = Runner(monkeypatch)
    pro5 = ctx("Surface Pro", sku="Surface_Pro_1796")
    assert rows(pro5)["pro5-sysctl"]["level"] == "optional"
    assert "pro5-sysctl" not in rows(ctx("Surface Pro 4"))
    fixes.get("pro5-sysctl").apply(pro5, lambda l: None)
    assert ["sysctl", "--system"] in r.calls
    fixes.get("pro5-sysctl").revert(pro5, lambda l: None)
    assert ["sysctl", "-w", "kernel.nmi_watchdog=1"] in r.calls
    assert not (root / "etc/sysctl.d/50-surface-companion-pro5.conf").exists()


def test_laptop_go_sleep_hook_is_executable_and_keeps_its_shebang(root, monkeypatch):
    Runner(monkeypatch)
    c = ctx("Surface Laptop Go")
    fixes.get("slg1-hibernate-touchpad").apply(c, lambda l: None)
    p = root / "usr/lib/systemd/system-sleep/surface-companion-hid-multitouch"
    text = p.read_text()
    assert text.startswith("#!/bin/sh\n" + MARK) and "modprobe -r hid_multitouch && modprobe hid_multitouch" in text
    assert p.stat().st_mode & 0o111
    assert "slg1-hibernate-touchpad" not in rows(ctx("Surface Laptop Go 2"))


def test_pulseaudio_fixes_only_with_real_pulseaudio(root, monkeypatch):
    Runner(monkeypatch, tools=("pulseaudio",))
    assert "pulseaudio-quality" in rows(ctx())
    assert "sls1-48k" in rows(ctx("Surface Laptop Studio")) and "sls1-48k" not in rows(ctx())
    Runner(monkeypatch, tools=("pulseaudio", "pipewire-pulse"))
    assert not {"pulseaudio-quality", "sls1-48k"} & set(rows(ctx("Surface Laptop Studio")))


def test_dock_tlp_only_with_tlp(root, monkeypatch):
    r = Runner(monkeypatch, tools=("tlp",))
    fixes.get("dock-tlp").apply(ctx(), lambda l: None)
    assert (root / "etc/tlp.d/99-surface-companion-dock.conf").read_text().endswith('USB_DENYLIST="045e:07c6"\n')
    assert ["tlp", "start"] in r.calls
    Runner(monkeypatch, tools=())
    assert "dock-tlp" not in rows(ctx())


# ---------------------------------------------------------------- libinput quirks (a shared file)

def test_quirk_blocks_are_added_and_removed_without_touching_your_sections(root, monkeypatch):
    Runner(monkeypatch)
    mine = "[My Mouse]\nMatchName=Foo\nAttrPressureRange=1:0\n"
    put(root, "/etc/libinput/local-overrides.quirks", mine)
    c = ctx("Surface Laptop Studio")
    r = rows(c)
    assert r["sls1-touchpad"]["level"] == "recommended" and r["sls1-slate-keyboard"]["level"] == "optional"
    fixes.get("sls1-touchpad").apply(c, lambda l: None)
    fixes.get("sls1-slate-keyboard").apply(c, lambda l: None)
    text = (root / "etc/libinput/local-overrides.quirks").read_text()
    assert text.startswith(mine) and "MatchProduct=0x09AF" in text and "ModelTabletModeNoSuspend=1" in text
    fixes.get("sls1-touchpad").revert(c, lambda l: None)
    text = (root / "etc/libinput/local-overrides.quirks").read_text()
    assert "0x09AF" not in text and "ModelTabletModeNoSuspend=1" in text and text.startswith(mine)
    fixes.get("sls1-slate-keyboard").revert(c, lambda l: None)
    assert (root / "etc/libinput/local-overrides.quirks").read_text() == mine


def test_quirk_file_created_and_removed_when_empty_and_your_own_section_is_respected(root, monkeypatch):
    Runner(monkeypatch)
    c = ctx("Surface Laptop Studio")
    fixes.get("sls1-touchpad").apply(c, lambda l: None)
    fixes.get("sls1-touchpad").revert(c, lambda l: None)
    assert not (root / "etc/libinput/local-overrides.quirks").exists()
    put(root, "/etc/libinput/local-overrides.quirks", "[Microsoft Surface Laptop Studio Touchpad]\nMatchVendor=0x045E\n")
    assert rows(c)["sls1-touchpad"]["status"] == "applied"
    with pytest.raises(RuntimeError, match="not added by this app"):
        fixes.get("sls1-touchpad").revert(c, lambda l: None)


def test_sls2_touchpad_only_for_old_iptsd_writes_three_pieces_and_undoes_them(root, monkeypatch):
    r = Runner(monkeypatch, {"iptsd": "iptsd 3.1.1\n"}, tools=("iptsd",))
    monkeypatch.setattr(models.hwpen, "restart_service", lambda: r.calls.append(["restart-iptsd"]))
    c = ctx("Surface Laptop Studio 2")
    assert rows(c)["sls2-touchpad"]["status"] == "available"
    fixes.get("sls2-touchpad").apply(c, lambda l: None)
    assert 'ATTRS{name}=="Intel Touch Host Controller*"' in (root / "etc/udev/rules.d/65-surface-companion-hide-raw-ithc.rules").read_text()
    assert "Product = 0x0C46" in (root / "etc/iptsd.d/50-surface-companion-sls2-touchpad.conf").read_text()
    assert "AttrPalmSizeThreshold=1750" in (root / "etc/libinput/local-overrides.quirks").read_text()
    assert ["udevadm", "control", "--reload-rules"] in r.calls and rows(c)["sls2-touchpad"]["status"] == "applied"
    fixes.get("sls2-touchpad").revert(c, lambda l: None)
    assert not (root / "etc/udev/rules.d/65-surface-companion-hide-raw-ithc.rules").exists()
    assert not (root / "etc/libinput/local-overrides.quirks").exists()
    Runner(monkeypatch, {"iptsd": "iptsd 3.2.0\n"}, tools=("iptsd",))
    assert "sls2-touchpad" not in rows(c)


# ---------------------------------------------------------------- LTE modem

def test_lte_modem_service_only_when_a_modem_is_there_and_finds_the_interface(root, monkeypatch):
    r = Runner(monkeypatch)
    c = ctx("Surface Go 2")
    assert "lte-modem" not in rows(c)
    put(root, "/sys/class/net/wwp0s20f0u3/cdc_ncm/rx_max", "")
    assert rows(c)["lte-modem"]["level"] == "optional"
    fixes.get("lte-modem").apply(c, lambda l: None)
    script = (root / "usr/local/libexec/surface-companion-lte-modem").read_text()
    assert "/sys/class/net/*/cdc_ncm" in script and "for v in 16383 16384" in script and "/net/wwan0" not in script and "/net/wwp0s20f0u3" not in script
    assert is_managed(models.LTE_UNIT) and ["systemctl", "enable", "--now", "surface-companion-lte-modem.service"] in r.calls
    fixes.get("lte-modem").revert(c, lambda l: None)
    assert not (root / "usr/local/libexec/surface-companion-lte-modem").exists() and not is_managed(models.LTE_UNIT)
    assert "lte-modem" in rows(ctx("Surface Pro", sku="Surface_Pro_1807"))                     # Pro 5 LTE


def test_lte_script_does_what_the_wiki_does(root, tmp_path):
    net = tmp_path / "sys/class/net/wwan0/cdc_ncm"
    net.mkdir(parents=True)
    (net / "rx_max").write_text("")
    (net / "tx_max").write_text("")
    script = models.LTE_SCRIPT_BODY.replace("/sys/class/net", str(tmp_path / "sys/class/net")) \
        .replace("systemctl try-restart ModemManager.service", f"echo restarted > {tmp_path}/mm")
    assert subprocess.run(["sh", "-c", script]).returncode == 0
    assert (net / "rx_max").read_text().strip() == "16384" and (net / "tx_max").read_text().strip() == "16384"
    assert (tmp_path / "mm").read_text().strip() == "restarted"


# ---------------------------------------------------------------- initramfs: SP9 buttons, Go 4 storage

def test_initramfs_fix_adds_ufs_on_go4_and_explains_sp9_buttons(root, monkeypatch):
    Runner(monkeypatch, modules=("surface_aggregator", "ufshcd_core", "ufshcd_pci", "pinctrl_tigerlake"))
    assert {"ufshcd_core", "ufshcd_pci"} <= set(catalog._initramfs_modules(ctx("Surface Go 4")))
    assert "ufshcd_core" not in catalog._initramfs_modules(ctx())
    assert "pinctrl_tigerlake" in catalog._initramfs_modules(ctx())
    assert "power and volume buttons" in rows(ctx())["initramfs-input"]["note"]
    assert "UFS" in rows(ctx("Surface Go 4"))["initramfs-input"]["note"]


# ---------------------------------------------------------------- advisories and auto-apply

def test_advisories_are_model_gated_and_never_auto_applied(root, monkeypatch):
    Runner(monkeypatch)
    r = rows(ctx("Surface Laptop 6"))
    assert r["sl6-shutdown"]["level"] == "advisory" and 'acpi_osi=\\"Windows 2022\\"' in r["sl6-shutdown"]["steps"]
    assert "sl4-amd-iommu" in rows(ctx("Surface Laptop 4", "amd")) and "sl4-amd-iommu" not in rows(ctx("Surface Laptop 4"))
    for model in ("Surface Go 2", "Surface Pro 8", "Surface Pro 10", "Surface Laptop Studio 2", "Surface 3"):
        assert any(x["level"] == "advisory" for x in rows(ctx(model)).values()), model
    st = auto.blank()
    for model in ("Surface Laptop 6", "Surface Go 2", "Surface Pro 8"):
        assert not [x for x, _ in auto.plan(fixes.evaluate(ctx(model)), st) if x["level"] == "advisory"]


def test_user_reported_fixes_are_never_recommended_except_on_evidence(root, monkeypatch):
    grub(root)
    Runner(monkeypatch, {"dmesg": ""}, tools=("update-grub", "iptsd", "tlp", "pulseaudio"))
    recommended = {f.id for f in fixes.all_fixes() if f.level == "recommended"}
    from_models = {f.id for f in models.fixes()}
    assert recommended & from_models == {"sls1-touchpad"}                                      # the one the wiki marks official
    for f in models.fixes():
        if f.id != "sls1-touchpad" and f.source.split("/")[-1] not in ("Installation-and-Setup", "thermald"):
            assert "Untested on hardware" in f.summary, f.id


def test_sl3_webcam_advice_states_the_real_limits(root, monkeypatch):
    Runner(monkeypatch)
    r = rows(ctx("Surface Laptop 3"))["sl3-webcam"]
    assert r["level"] == "advisory" and "640×480" in r["summary"] and "1280×720" in r["summary"]
    assert "-input_format mjpeg" in r["steps"] and "OBS" in r["steps"]


# ---------------------------------------------------------------- iptsd palm rejection (any model with a touchscreen)

def test_palm_rejection_is_an_optional_drop_in_with_a_restart(root, monkeypatch):
    r = Runner(monkeypatch, tools=("iptsd",))
    monkeypatch.setattr(models.hwpen, "restart_service", lambda: r.calls.append(["restart-iptsd"]))
    c = ctx("Surface Book 2")
    assert "iptsd-palm-rejection" not in rows(c)                                              # no touchscreen found
    put(root, "/proc/bus/input/devices", 'I: Bus=0003\nN: Name="IPTS Touchscreen"\nH: Handlers=mouse0 event5\n')
    row = rows(c)["iptsd-palm-rejection"]
    assert row["level"] == "optional" and row["status"] == "available"
    assert "iptsd-palm-rejection" not in {x["id"] for x, _ in auto.plan(fixes.evaluate(c), auto.blank())}
    fixes.get("iptsd-palm-rejection").apply(c, lambda l: None)
    text = (root / "etc/iptsd.d/60-surface-companion-palm-rejection.conf").read_text()
    assert text.endswith("[Touchscreen]\nDisableOnPalm = true\nDisableOnStylus = true\n") and r.calls[-1] == ["restart-iptsd"]
    assert rows(c)["iptsd-palm-rejection"]["status"] == "applied"
    fixes.get("iptsd-palm-rejection").revert(c, lambda l: None)
    assert not (root / "etc/iptsd.d/60-surface-companion-palm-rejection.conf").exists()
    Runner(monkeypatch, tools=())
    assert "iptsd-palm-rejection" not in rows(c)                                              # iptsd not installed
