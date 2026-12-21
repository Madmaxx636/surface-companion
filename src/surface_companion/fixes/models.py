"""Per-model fixes from the linux-surface wiki device pages.

Most of these come from a single user's report on the wiki, not from the maintainers, so they are optional (applied
only by hand or when marked "Keep applied") and say "Untested on hardware" in their summary. The exceptions are
recommended only where the wiki marks them as the fix for that model, or where the problem itself shows up live
(the GPE interrupt storm in the kernel log).
"""
from __future__ import annotations

import re

from .. import sysfs
from ..hw import pen as hwpen
from . import bootloader
from .base import Ctx, Fix, Log, is_managed, remove_managed, sh, write_managed

WIKI = "https://github.com/linux-surface/linux-surface/wiki/"
UNTESTED = " Untested on hardware: from a user report on the wiki."
UNTESTED_ISSUE = " Untested here: from a report in the linux-surface issue tracker; the issue is linked."

SP9 = ("Surface Pro 9",)
SP10 = ("Surface Pro 10",)
SL6 = ("Surface Laptop 6",)
SL4 = ("Surface Laptop 4",)
SLS1 = ("Surface Laptop Studio",)
SLS2 = ("Surface Laptop Studio 2",)
SLG1 = ("Surface Laptop Go",)
GO_LTE = ("Surface Go", "Surface Go 2", "Surface Go 3")


def is_pro5(c: Ctx) -> bool:
    return c.dev.is_pro_4_or_5 and not c.dev.model_in(("Surface Pro 4",))


# ------------------------------------------------------------------ generic helpers

def file_fix(path: str, body: str, mode: int = 0o644, after_apply=None, after_revert=None):
    """detect/apply/revert for a fix that is one managed file. A file you made at the same path counts as applied
    and is never overwritten or removed."""
    def detect(c: Ctx) -> str:
        return "applied" if sysfs.p(path).exists() else "available"

    def apply(c: Ctx, log: Log) -> None:
        if sysfs.p(path).exists() and not is_managed(path):
            log(f"{path} already exists and was not made by this app; leaving it as it is")
            return
        write_managed(path, body, mode)
        log(f"wrote {path}")
        if after_apply:
            after_apply(c, log)

    def revert(c: Ctx, log: Log) -> None:
        if sysfs.p(path).exists() and not is_managed(path):
            raise RuntimeError(f"{path} was not made by this app; remove it yourself if you want it gone")
        remove_managed(path)
        if after_revert:
            after_revert(c, log)
    return detect, apply, revert


def arg_fix(arg: str):
    """detect/apply/revert for a kernel command-line argument."""
    def detect(c: Ctx) -> str:
        return "applied" if bootloader.in_use(arg) or bootloader.in_config(arg) else "available"
    return detect, (lambda c, log: bootloader.add(arg, log)), (lambda c, log: bootloader.remove(arg, log))


QUIRKS = "/etc/libinput/local-overrides.quirks"


def _block_marks(fid: str) -> tuple[str, str]:
    return f"# >>> Surface Companion: {fid}", f"# <<< Surface Companion: {fid}"


def quirk_fix(fid: str, section: str):
    """detect/apply/revert for a section in /etc/libinput/local-overrides.quirks, a file people also edit by hand.
    The section goes between two marker lines; undo removes only that block. A section with the same [name] that
    you wrote yourself counts as applied."""
    begin, end = _block_marks(fid)
    name = section.strip().splitlines()[0]

    def detect(c: Ctx) -> str:
        txt = sysfs.read(QUIRKS, "") or ""
        return "applied" if begin in txt or name in txt else "available"

    def apply(c: Ctx, log: Log) -> None:
        txt = sysfs.read(QUIRKS, "") or ""
        if begin in txt or name in txt:
            log(f"{name} is already in {QUIRKS}")
            return
        p = sysfs.p(QUIRKS)
        p.parent.mkdir(parents=True, exist_ok=True)
        sep = "" if not txt or txt.endswith("\n\n") else ("\n" if txt.endswith("\n") else "\n\n")
        p.write_text(f"{txt}{sep}{begin}\n{section.strip()}\n{end}\n")
        log(f"added {name} to {QUIRKS}; log out and back in (or restart) for libinput to read it")

    def revert(c: Ctx, log: Log) -> None:
        txt = sysfs.read(QUIRKS, "") or ""
        if begin not in txt:
            if name in txt:
                raise RuntimeError(f"{name} in {QUIRKS} was not added by this app; remove it there yourself")
            return
        new = re.sub(rf"\n?{re.escape(begin)}\n.*?{re.escape(end)}\n?", "\n", txt, flags=re.S).strip("\n")
        if new:
            sysfs.p(QUIRKS).write_text(new + "\n")
        else:
            sysfs.p(QUIRKS).unlink()
    return detect, apply, revert


def module_present(name: str) -> bool:
    r = sysfs.run(["modinfo", "-F", "name", name])
    return r.returncode == 0 and bool(r.stdout.strip())


# ------------------------------------------------------------------ 12th gen: GPE interrupt storm

GPE_RE = re.compile(r"No handler or method for GPE [0-9A-Fa-f]+")


def gpe_storm() -> bool:
    """The kernel log of this boot shows the flood the wiki describes (a handful of lines is normal)."""
    out = sysfs.run(["dmesg"], timeout=10).stdout or ""
    return len(GPE_RE.findall(out)) >= 10


# ------------------------------------------------------------------ iptsd

def restart_iptsd(c: Ctx, log: Log) -> None:
    try:
        hwpen.restart_service()
        log("restarted iptsd")
    except Exception as e:  # noqa: BLE001 - the file is in place; it takes effect at the next boot anyway
        log(f"could not restart iptsd now ({e}); restart to apply")


def iptsd_version() -> tuple[int, ...] | None:
    r = sysfs.run(["iptsd", "--version"])
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", (r.stdout or "") + (r.stderr or ""))
    return tuple(int(x or 0) for x in m.groups()) if m else None


def old_iptsd() -> bool:
    v = iptsd_version()
    return v is not None and v <= (3, 1, 1)


# ------------------------------------------------------------------ LTE modem

LTE_SCRIPT = "/usr/local/libexec/surface-companion-lte-modem"
LTE_UNIT = "/etc/systemd/system/surface-companion-lte-modem.service"
LTE_SCRIPT_BODY = """#!/bin/sh
# Wake the Surface LTE modem for ModemManager: set the CDC NCM buffer sizes to 16383, then 16384 (wiki: LTE-modem).
# Finds the interface instead of assuming wwan0 or wwp0s20f0u3.
found=0
for d in /sys/class/net/*/cdc_ncm; do
    [ -e "$d/rx_max" ] || continue
    found=1
    for v in 16383 16384; do
        echo "$v" > "$d/rx_max"
        echo "$v" > "$d/tx_max"
    done
done
[ "$found" = 1 ] && systemctl try-restart ModemManager.service
exit 0
"""
LTE_UNIT_BODY = f"""[Unit]
Description=Surface Companion: make the LTE modem visible to ModemManager
After=ModemManager.service
Wants=ModemManager.service

[Service]
Type=oneshot
ExecStart={LTE_SCRIPT}

[Install]
WantedBy=multi-user.target
"""


def lte_modem_present() -> bool:
    return bool(sysfs.glob("/sys/class/net/*/cdc_ncm/rx_max"))


def lte_detect(c: Ctx) -> str:
    return "applied" if is_managed(LTE_UNIT) else "available"


def lte_apply(c: Ctx, log: Log) -> None:
    write_managed(LTE_SCRIPT, LTE_SCRIPT_BODY, 0o755)
    try:
        write_managed(LTE_UNIT, LTE_UNIT_BODY)
        sh(["systemctl", "daemon-reload"], log)
        sh(["systemctl", "enable", "--now", "surface-companion-lte-modem.service"], log)
    except Exception:
        remove_managed(LTE_UNIT)
        remove_managed(LTE_SCRIPT)
        raise


def lte_revert(c: Ctx, log: Log) -> None:
    if is_managed(LTE_UNIT):
        sysfs.run(["systemctl", "disable", "surface-companion-lte-modem.service"], timeout=30)
    remove_managed(LTE_UNIT)
    remove_managed(LTE_SCRIPT)
    sysfs.run(["systemctl", "daemon-reload"], timeout=30)


# ------------------------------------------------------------------ PulseAudio

def pulseaudio_server() -> bool:
    """Real PulseAudio, not PipeWire's PulseAudio replacement (PipeWire already resamples well and runs at 48 kHz)."""
    return sysfs.have("pulseaudio") and not sysfs.have("pipewire-pulse")


# ------------------------------------------------------------------ the list

def fixes() -> list[Fix]:
    gpe = arg_fix("pci=hpiosize=0")
    psr2 = arg_fix("i915.enable_psr2_sel_fetch=0")
    guc = arg_fix("i915.enable_guc=3")
    dsp = arg_fix("snd_intel_dspcfg.dsp_driver=2")
    hib = file_fix("/etc/systemd/sleep.conf.d/50-surface-companion-hibernate.conf", "[Sleep]\nHibernateMode=reboot\n")
    cal = file_fix("/etc/iptsd.d/91-surface-companion-calibration.conf",
                   "[Contacts]\nActivationThreshold = 24\nDeactivationThreshold = 20\nOrientationThresholdMax = 5\n",
                   after_apply=restart_iptsd, after_revert=restart_iptsd)
    sls1_pad = quirk_fix("sls1-touchpad", """
[Microsoft Surface Laptop Studio Touchpad]
MatchVendor=0x045E
MatchProduct=0x09AF
MatchUdevType=touchpad
AttrPressureRange=25:10
AttrPalmPressureThreshold=500
""")
    sls1_slate = quirk_fix("sls1-slate-keyboard", """
[Microsoft Surface Laptop Studio Built-In Peripherals]
MatchName=*Microsoft Surface*
MatchDMIModalias=dmi:*svnMicrosoftCorporation:*pnSurfaceLaptopStudio:*
ModelTabletModeNoSuspend=1
""")
    nv = file_fix("/etc/modprobe.d/surface-companion-nvidia-pm.conf", 'options nvidia "NVreg_DynamicPowerManagement=0x00"\n')
    sls2_udev = "/etc/udev/rules.d/65-surface-companion-hide-raw-ithc.rules"
    sls2_iptsd = "/etc/iptsd.d/50-surface-companion-sls2-touchpad.conf"
    sls2_quirk = quirk_fix("sls2-touchpad", """
[Microsoft Surface Laptop Studio 2 Touchpad (IPTSD)]
MatchName=IPTSD Virtual Touchpad 045E:0C46
MatchUdevType=touchpad
AttrSizeHint=120x77
AttrInputProp=+INPUT_PROP_PRESSUREPAD
AttrTouchSizeRange=20:10
AttrThumbSizeThreshold=1350
AttrPalmSizeThreshold=1750
""")

    def sls2_detect(c):
        return "applied" if is_managed(sls2_udev) and is_managed(sls2_iptsd) and sls2_quirk[0](c) == "applied" \
            else "available"

    def sls2_apply(c, log):
        done = []
        try:
            for path, body in ((sls2_udev,
                                'SUBSYSTEM=="input", ATTRS{name}=="Intel Touch Host Controller*", \\\n'
                                '  ENV{LIBINPUT_IGNORE_DEVICE}="1", \\\n'
                                '  ENV{ID_INPUT}="", ENV{ID_INPUT_TOUCHSCREEN}="", ENV{ID_INPUT_TOUCHPAD}="", \\\n'
                                '  ENV{ID_INPUT_MOUSE}="", ENV{ID_INPUT_TABLET}=""\n'),
                               (sls2_iptsd, "[Device]\nVendor = 0x045E\nProduct = 0x0C46\n\n[Touchpad]\nDisableOnPalm = true\n\n"
                                            "[Contacts]\nPositionThresholdMax = 5.0\n")):
                write_managed(path, body)
                done.append(path)
            sls2_quirk[1](c, log)
        except Exception:
            for p in done:
                remove_managed(p)
            raise
        sh(["udevadm", "control", "--reload-rules"], log)
        restart_iptsd(c, log)

    def sls2_revert(c, log):
        sls2_quirk[2](c, log)
        remove_managed(sls2_udev)
        remove_managed(sls2_iptsd)
        sh(["udevadm", "control", "--reload-rules"], log)
        restart_iptsd(c, log)

    slg_hook = file_fix("/usr/lib/systemd/system-sleep/surface-companion-hid-multitouch", """#!/bin/sh
# Reload hid-multitouch after waking from hibernation: the Surface Laptop Go touchpad is dead otherwise.
case "$1/$2" in
    post/hibernate|post/hybrid-sleep|post/suspend-then-hibernate)
        modprobe -r hid_multitouch && modprobe hid_multitouch ;;
esac
exit 0
""", mode=0o755)
    dock = file_fix("/etc/tlp.d/99-surface-companion-dock.conf", 'USB_DENYLIST="045e:07c6"\n',
                    after_apply=lambda c, log: sh(["tlp", "start"], log) if sysfs.have("tlp") else None)
    pulse = file_fix("/etc/pulse/daemon.conf.d/50-surface-companion.conf", "resample-method = speex-float-5\n")
    pulse48 = file_fix("/etc/pulse/daemon.conf.d/51-surface-companion-48k.conf",
                       "default-sample-rate = 48000\nalternate-sample-rate = 48000\n")
    sysctl = file_fix("/etc/sysctl.d/50-surface-companion-pro5.conf",
                      "kernel.nmi_watchdog = 0\nvm.dirty_writeback_centisecs = 1500\n",
                      after_apply=lambda c, log: sh(["sysctl", "--system"], log),
                      after_revert=lambda c, log: (sh(["sysctl", "-w", "kernel.nmi_watchdog=1"], log),
                                                   sh(["sysctl", "-w", "vm.dirty_writeback_centisecs=500"], log)))
    can_boot = bootloader.can_manage

    return [
        # --- kernel arguments
        Fix("gpe-storm", "Overheating from an ACPI interrupt flood (12th gen)",
            "The kernel log fills with \"No handler or method for GPE\" errors, often after closing the lid on AC "
            "or plugging in Thunderbolt, and the CPU runs hot. Adds pci=hpiosize=0. Recommended when the flood "
            "shows in this boot's kernel log." + UNTESTED,
            "Thermals", WIKI + "Surface-Pro-9", "optional",
            applies=lambda c: c.dev.model_in(SP9 + SL6) and can_boot(),
            detect=gpe[0], apply=gpe[1], revert=gpe[2], reboot=True,
            recommend=lambda c: gpe_storm()),
        Fix("sp10-psr2", "Freezes when going to sleep (Surface Pro 10)",
            "Adds i915.enable_psr2_sel_fetch=0, which stops s2idle freezing the display." + UNTESTED,
            "Power", WIKI + "Surface-Pro-10", "optional",
            applies=lambda c: c.dev.model_in(SP10) and c.dev.cpu_vendor == "intel" and can_boot(),
            detect=psr2[0], apply=psr2[1], revert=psr2[2], reboot=True),
        Fix("sl4-guc", "Lower idle power use (Surface Laptop 4, Intel)",
            "Adds i915.enable_guc=3, reported to save 1 to 2 W at idle." + UNTESTED,
            "Power", WIKI + "Surface-Laptop-4", "optional",
            applies=lambda c: c.dev.model_in(SL4) and c.dev.cpu_vendor == "intel" and can_boot(),
            detect=guc[0], apply=guc[1], revert=guc[2], reboot=True),
        Fix("surface3-audio", "Audio plays a single tone (Surface 3)",
            "Adds snd_intel_dspcfg.dsp_driver=2 so the older audio driver is used instead of SOF." + UNTESTED,
            "Audio", WIKI + "Surface-3", "optional",
            applies=lambda c: c.dev.model_in(("Surface 3",)) and can_boot(),
            detect=dsp[0], apply=dsp[1], revert=dsp[2], reboot=True),
        # --- Surface Pro 9
        Fix("sp9-hibernate", "Hibernate fails (Surface Pro 9)",
            "Sets systemd's HibernateMode=reboot in a drop-in file." + UNTESTED,
            "Power", WIKI + "Surface-Pro-9", "optional",
            applies=lambda c: c.dev.model_in(SP9), detect=hib[0], apply=hib[1], revert=hib[2], reboot=True),
        Fix("sp9-touch-calibration", "Erratic touchscreen (Surface Pro 9)",
            "Writes the calibration values from iptsd issue 171 to /etc/iptsd.d and restarts iptsd. Remove other "
            "calibration files in /etc/iptsd.d first." + UNTESTED,
            "Touch", WIKI + "Surface-Pro-9", "optional",
            applies=lambda c: c.dev.model_in(SP9) and sysfs.have("iptsd"),
            detect=cal[0], apply=cal[1], revert=cal[2]),
        # --- Surface Laptop Studio
        Fix("sls1-touchpad", "Touchpad cursor doesn't move (Surface Laptop Studio)",
            "libinput mistakes fingers for palms on this touchpad. Adds the wiki's pressure quirk to "
            "/etc/libinput/local-overrides.quirks. Log out and back in afterwards.",
            "Input", WIKI + "Surface-Laptop-Studio", "recommended",
            applies=lambda c: c.dev.model_in(SLS1), detect=sls1_pad[0], apply=sls1_pad[1], revert=sls1_pad[2]),
        Fix("sls1-slate-keyboard", "Keyboard stays off in slate or stage mode (Surface Laptop Studio, Wayland)",
            "Adds ModelTabletModeNoSuspend=1 for the built-in keyboard and touchpad, so they keep working when the "
            "screen is pulled forward." + UNTESTED,
            "Input", WIKI + "Surface-Laptop-Studio", "optional",
            applies=lambda c: c.dev.model_in(SLS1), detect=sls1_slate[0], apply=sls1_slate[1], revert=sls1_slate[2]),
        Fix("sls1-nvidia-power", "NVIDIA GPU stuck at 10 W (Surface Laptop Studio)",
            "Turns off the NVIDIA driver's runtime power management so the GPU can use its full power after it "
            "wakes. Costs battery life." + UNTESTED,
            "Graphics", WIKI + "Surface-Laptop-Studio", "optional",
            applies=lambda c: c.dev.model_in(SLS1) and module_present("nvidia"),
            detect=nv[0], apply=nv[1], revert=nv[2], reboot=True),
        Fix("sls2-touchpad", "Touchpad drops swipes and palms (Surface Laptop Studio 2, iptsd 3.1.1 or older)",
            "Hides the duplicate raw touch devices from libinput, turns on palm rejection in iptsd and adds the "
            "wiki's libinput size quirk. Only offered for iptsd 3.1.1 and older; newer iptsd has these fixes."
            + UNTESTED,
            "Input", WIKI + "Surface-Laptop-Studio-2", "optional",
            applies=lambda c: c.dev.model_in(SLS2) and sysfs.have("iptsd") and old_iptsd(),
            detect=sls2_detect, apply=sls2_apply, revert=sls2_revert, reboot=True),
        # --- other models
        Fix("slg1-hibernate-touchpad", "Touchpad dead after hibernate (Surface Laptop Go)",
            "Reloads hid-multitouch after waking from hibernation, with a systemd sleep hook." + UNTESTED,
            "Input", WIKI + "Surface-Laptop-Go", "optional",
            applies=lambda c: c.dev.model_in(SLG1), detect=slg_hook[0], apply=slg_hook[1], revert=slg_hook[2]),
        Fix("lte-modem", "LTE modem doesn't show up (Surface Go and Pro 5 LTE)",
            "At every boot, sets the modem's CDC NCM buffer sizes the way the wiki describes and restarts "
            "ModemManager. Finds the modem's interface instead of assuming its name. If it still doesn't appear, "
            "start Windows once and set the modem to use the SIM card rather than the eSIM." + UNTESTED,
            "Network", WIKI + "LTE-modem", "optional",
            applies=lambda c: (c.dev.model_in(GO_LTE) or is_pro5(c)) and lte_modem_present(),
            detect=lte_detect, apply=lte_apply, revert=lte_revert),
        Fix("pro5-sysctl", "Fewer wake-ups on battery (Surface Pro 5)",
            "The linux-surface contrib sysctl settings for the Surface Pro 5: no NMI watchdog, and disk writes "
            "batched every 15 s.",
            "Power", "https://github.com/linux-surface/linux-surface/tree/master/contrib/thermald", "optional",
            applies=is_pro5, detect=sysctl[0], apply=sysctl[1], revert=sysctl[2]),
        Fix("dock-tlp", "Surface Dock network drops with TLP",
            "TLP's USB autosuspend makes the Surface Dock's Ethernet adapter hang. Excludes the dock (045e:07c6) "
            "from autosuspend. If you set USB_DENYLIST yourself in another TLP file, add the dock there instead."
            + UNTESTED,
            "Network", WIKI + "Surface-Dock", "optional",
            applies=lambda c: c.dev.is_surface and sysfs.have("tlp"), detect=dock[0], apply=dock[1], revert=dock[2]),
        Fix("pulseaudio-quality", "Low audio quality (PulseAudio)",
            "Sets PulseAudio's resampler to speex-float-5, as the setup guide suggests. Not needed with PipeWire. "
            "Takes effect after you log out and back in.",
            "Audio", WIKI + "Installation-and-Setup", "optional",
            applies=lambda c: c.dev.is_surface and pulseaudio_server(), detect=pulse[0], apply=pulse[1], revert=pulse[2]),
        Fix("sls1-48k", "Speakers sound bad at 44.1 kHz (Surface Laptop Studio, PulseAudio)",
            "Runs PulseAudio at 48 kHz. PipeWire already does." + UNTESTED,
            "Audio", WIKI + "Surface-Laptop-Studio", "optional",
            applies=lambda c: c.dev.model_in(SLS1) and pulseaudio_server(),
            detect=pulse48[0], apply=pulse48[1], revert=pulse48[2]),
    ]


# ------------------------------------------------------------------ advisories: documented, but not safe to automate

def advisories() -> list[Fix]:
    def adv(fid, title, summary, category, page, applies, steps):
        return Fix(fid, title, summary, category, WIKI + page, "advisory", applies=applies,
                   detect=lambda c: "available", steps=steps)
    m = lambda *models: (lambda c: c.dev.model_in(models))   # noqa: E731
    amd = lambda *models: (lambda c: c.dev.model_in(models) and c.dev.cpu_vendor == "amd")   # noqa: E731
    return [
        adv("sl6-shutdown", "Shutdown doesn't power off (Surface Laptop 6)",
            "A user reports that the kernel argument acpi_osi=\"Windows 2022\" fixes it. Its quotes and space make it "
            "unsafe to add automatically.", "Boot", "Surface-Laptop-6", m(*SL6),
            'With GRUB, add acpi_osi=\\"Windows 2022\\" to the end of GRUB_CMDLINE_LINUX in /etc/default/grub, then '
            "run sudo grub-mkconfig -o /boot/grub/grub.cfg (or sudo update-grub) and restart."),
        adv("sl4-amd-iommu", "Screen freezes with corruption at boot (Surface Laptop 4, AMD)",
            "Reported to be the IOMMU blocking the AMD security processor. The workaround turns the IOMMU off, which "
            "removes a security protection, so the app won't apply it.", "Graphics", "Surface-Laptop-4",
            amd(*SL4), "Only if you see this freeze: try amd_iommu=force_isolation on the kernel command line "
            "first; amd_iommu=off iommu=off is the last resort."),
        adv("sl4-amd-audio", "Static instead of sound after using Windows (Surface Laptop 4, AMD)",
            "The audio chip keeps a state from Windows.", "Audio", "Surface-Laptop-4", amd(*SL4),
            "Shut down completely (not restart) before starting Linux."),
        adv("go2-deep-sleep", "Don't force deep sleep (Surface Go 2)",
            "mem_sleep_default=deep is known to hang on resume on this model. Stay on s2idle.", "Power",
            "Surface-Go-2", m("Surface Go 2"), "If you added mem_sleep_default=deep to the kernel command line, "
            "remove it."),
        adv("go-sd-s0ix", "SD card reader keeps the battery draining in sleep (Surface Go 1 and 2)",
            "The SD reader stops the device reaching its lowest sleep state.", "Power", "Surface-Go-2",
            m("Surface Go", "Surface Go 2"), "If you don't use the SD slot, turn the reader off in the UEFI "
            "settings (hold Volume Up while powering on)."),
        adv("go-boot-order", "Windows Boot Manager moves back to the top of the boot order (Surface Go 1 and 2)",
            "Changing EFI boot entries by hand can leave the device unable to boot, so the app won't do it.", "Boot",
            "Surface-Go-2", m("Surface Go", "Surface Go 2"),
            "Set the boot order in the UEFI settings. If you use efibootmgr, read the wiki's note about efibootmgr 18 "
            "first and keep a recovery USB at hand."),
        adv("go1-uefi-1034", "Avoid UEFI 1.0.34.0 on eMMC models (Surface Go 1)",
            "Users report \"No Bootable Device\" after this firmware update on eMMC models.", "Boot", "Surface-Go",
            m("Surface Go"), "Don't install that UEFI update from Windows Update on an eMMC Surface Go."),
        adv("surface3-lte-sim", "LTE modem missing (Surface 3)", "The modem only appears if a SIM was in at power on.",
            "Network", "Surface-3", m("Surface 3"), "Insert the SIM card, then shut down and start again."),
        adv("sp9-secure-core", "Can't start from a USB drive (Surface Pro 9)",
            "Secured-core settings block starting other operating systems.", "Boot", "Surface-Pro-9", m(*SP9),
            "Turn off the Secured-core options in the UEFI settings before installing Linux."),
        adv("sp8-uefi", "Only the Windows logo shows when starting GRUB (Surface Pro 8)",
            "Users report a UEFI version that stops GRUB-based systems starting; see linux-surface issue 1179.", "Boot",
            "Surface-Pro-8", m("Surface Pro 8"), "Follow issue 1179 on the linux-surface tracker for the UEFI "
            "versions that work."),
        adv("sp10-mok", "Restart loop when enrolling a Secure Boot key (Surface Pro 10)",
            "Enrolling a key through shim's MOK manager reportedly loops on this model.", "Boot", "Surface-Pro-10",
            m(*SP10), "Users had success with sbctl and its --microsoft option instead of MOK enrolment. Keep a way "
            "to turn Secure Boot off at hand."),
        adv("sls2-s2idle", "Hangs going to sleep (Surface Laptop Studio 2 with NVIDIA)",
            "A fix (a sleep hook that unbinds the touch controller, plus an NVIDIA option) is waiting in linux-surface "
            "pull request 2406 and isn't published yet.", "Power", "Surface-Laptop-Studio-2", m(*SLS2),
            "Watch pull request 2406 on github.com/linux-surface/linux-surface; the app will add the fix once it is "
            "merged."),
        adv("studio-touch-pen", "Touch stops after using the pen (Surface Studio)",
            "Known issue 2236 on the linux-surface tracker.", "Touch", "Surface-Studio", m("Surface Studio"),
            "Restart to get touch back."),
        adv("sl3-webcam", "Webcam is slow or low resolution (Surface Laptop 3)",
            "Without MJPEG the camera tops out at 640×480. It only sends 1280×720 as MJPEG (compressed video).",
            "Camera", "Surface-Laptop-3", m("Surface Laptop 3"),
            "Pick MJPEG to get 1280×720. Browsers and most video-call apps do this on their own; in OBS choose MJPEG "
            "as the video format, and with ffmpeg add -input_format mjpeg."),
        adv("sp8-camera-flip", "Camera image is upside down (Surface Pro 8)",
            "The sensor is mounted upside down.", "Camera", "Surface-Pro-8", m("Surface Pro 8"),
            "Rotate the image in your camera app, or with libcamera's cam tool use -o with rot180."),
    ]
