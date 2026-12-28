"""The hotfix catalogue, collected from the linux-surface wiki and repository.

Each entry cites the page it comes from. Fixes that need hardware or firmware we cannot
safely change from here are advisories: the app tells you, it does not guess.
"""
from __future__ import annotations

import os
import re
import urllib.request

from .. import sysfs
from ..device import REBOOT_PCI_MODELS, MARVELL_MODELS, INTEL_12TH, PINCTRL_ICELAKE, PINCTRL_TIGERLAKE
from ..hw import bluetooth, camera as hwcamera, sleep as _sleep, touchpad as hwtouchpad, wireless
from ..pkg import planner as _planner
from . import baseset, steam, dgpu, general, memory, models, pl4, community, virtualcam
from . import bootloader
from .base import Ctx, Fix, Log, is_managed, remove_managed, sh, write_managed

WIKI = "https://github.com/linux-surface/linux-surface/wiki/"
RAW = "https://raw.githubusercontent.com/linux-surface/linux-surface/master/"


def _file_state(path: str):
    return lambda ctx: "applied" if is_managed(path) else "available"


def _systemctl(*args: str, log: Log, check: bool = True) -> None:
    if check:
        sh(["systemctl", *args], log)
    else:
        sysfs.run(["systemctl", *args])


# ------------------------------------------------------------------ encrypted-disk keyboard

INITRAMFS_BEGIN = "# BEGIN surface-companion"
INITRAMFS_END = "# END surface-companion"


def _initramfs_modules(ctx: Ctx) -> list[str]:
    d = ctx.dev
    mods = ["surface_aggregator", "surface_aggregator_registry", "surface_aggregator_hub", "surface_hid_core", "8250_dw"]
    mods.append("surface_kbd" if d.model_in(("Surface Laptop", "Surface Laptop 2")) else "surface_hid")
    if d.cpu_vendor == "intel":
        mods += ["intel_lpss", "intel_lpss_pci"]
        if d.model_in(PINCTRL_ICELAKE):
            mods.append("pinctrl_icelake")
        elif d.model_in(PINCTRL_TIGERLAKE):
            mods.append("pinctrl_tigerlake")
    elif d.cpu_vendor == "amd":
        mods.append("pinctrl_amd")
    if d.model_in(("Surface Go 4",)):
        mods += ["ufshcd_core", "ufshcd_pci"]        # its UFS storage, or the initramfs can't find the disk (wiki: Surface-Go-4)
    have = []
    for m in mods:
        r = sysfs.run(["modinfo", "-F", "name", m])
        if r.returncode == 0 and r.stdout.strip():
            have.append(m)
    return have


def _encrypted(ctx: Ctx) -> bool:
    return any(ln.strip() and not ln.lstrip().startswith("#")
               for ln in (sysfs.read("/etc/crypttab", "") or "").splitlines())


_DRACUT_CONF = "/etc/dracut.conf.d/50-surface-companion.conf"
_MKINITCPIO_CONF = "/etc/mkinitcpio.conf.d/50-surface-companion.conf"
_TOOLS_FILE = "/etc/initramfs-tools/modules"


def _initramfs_conf(ctx: Ctx) -> tuple[str, str]:
    return {"dracut": (_DRACUT_CONF, "dracut"), "mkinitcpio": (_MKINITCPIO_CONF, "mkinitcpio"),
            "initramfs-tools": (_TOOLS_FILE, "initramfs-tools")}.get(ctx.distro.initramfs, ("", ""))


def _tools_block_present() -> bool:
    return INITRAMFS_BEGIN in (sysfs.read(_TOOLS_FILE, "") or "")


def _initramfs_detect(ctx: Ctx) -> str:
    # any of our marks counts, including one left by an earlier run that used a different tool
    return "applied" if (_tools_block_present() or is_managed(_DRACUT_CONF) or is_managed(_MKINITCPIO_CONF)) \
        else "available"


def _initramfs_note(ctx: Ctx) -> str:
    if ctx.dev.model_in(("Surface Pro 9",)):
        return ("On the Surface Pro 9 this also fixes power and volume buttons that only work sometimes (a race with "
                "pinctrl_tigerlake loading late; linux-surface issue 1392), even without disk encryption.")
    if ctx.dev.model_in(("Surface Go 4",)):
        return ("On the Surface Go 4 this also adds the UFS storage drivers, so the initramfs can find the disk "
                "(\"volume not found\" at boot, especially with disk encryption).")
    return ("" if _encrypted(ctx) else
            "Only needed with an encrypted disk. This system has none configured (/etc/crypttab is empty), "
            "so you can skip this.")


def _usable_kernels() -> list[str]:
    """Kernels with a real module tree and image; leftover folders from removed kernels are ignored."""
    out = []
    for d in sysfs.glob("/usr/lib/modules/*") + sysfs.glob("/lib/modules/*"):
        k = d.name
        if k in out or not sysfs.p(d / "modules.dep").exists():
            continue
        if sysfs.p(f"/boot/vmlinuz-{k}").exists() or sysfs.p(d / "vmlinuz").exists():
            out.append(k)
    return sorted(out)


def _dracut_target(k: str) -> str:
    for cand in (f"/boot/initramfs-{k}.img", f"/boot/initrd.img-{k}"):
        if sysfs.p(cand).exists():
            return cand
    return ""


def _rebuild_initramfs(ctx: Ctx, kind: str, log: Log) -> None:
    if kind == "initramfs-tools":
        sh(["update-initramfs", "-u", "-k", "all"], log, 900)
    elif kind == "mkinitcpio":
        sh(["mkinitcpio", "-P"], log, 900)
    elif kind == "dracut":
        running = ctx.dev.kernel
        failed, rebuilt = [], 0
        for k in _usable_kernels():
            target = _dracut_target(k)
            if not target:
                log(f"skipping {k}: no existing initramfs to replace")
                continue
            try:
                sh(["dracut", "--force", "--kver", k, target], log, 900)
                rebuilt += 1
            except RuntimeError:
                failed.append(k)
                log(f"{k}: rebuild failed; carrying on with the others")
        if not rebuilt:
            raise RuntimeError("No installed kernel with an existing initramfs was found to rebuild")
        if running in failed:
            raise RuntimeError("Could not rebuild the initramfs for the running kernel: " + running)


def _initramfs_write_config(kind: str, mods: list[str]) -> None:
    if kind == "initramfs-tools":
        txt = sysfs.read(_TOOLS_FILE, "") or ""
        txt = re.sub(rf"\n?{INITRAMFS_BEGIN}.*?{INITRAMFS_END}\n?", "\n", txt, flags=re.S)
        txt += f"\n{INITRAMFS_BEGIN}\n" + "\n".join(mods) + f"\n{INITRAMFS_END}\n"
        sysfs.write(_TOOLS_FILE, txt)
    elif kind == "dracut":
        write_managed(_DRACUT_CONF, 'add_drivers+=" ' + " ".join(mods) + ' "\n')
    elif kind == "mkinitcpio":
        write_managed(_MKINITCPIO_CONF, "MODULES+=(" + " ".join(mods) + ")\n")


def _initramfs_remove_config() -> None:
    txt = sysfs.read(_TOOLS_FILE)
    if txt is not None and INITRAMFS_BEGIN in txt:
        sysfs.write(_TOOLS_FILE, re.sub(rf"\n?{INITRAMFS_BEGIN}.*?{INITRAMFS_END}\n?", "\n", txt, flags=re.S))
    remove_managed(_DRACUT_CONF)
    remove_managed(_MKINITCPIO_CONF)


def _initramfs_apply(ctx: Ctx, log: Log) -> None:
    kind = ctx.distro.initramfs
    if not kind:
        raise RuntimeError("No supported initramfs tool found")
    mods = _initramfs_modules(ctx)
    if not mods:
        raise RuntimeError("None of the Surface input modules were found for the running kernel")
    if not ctx.dev.surface_kernel:
        log("note: you are not running the linux-surface kernel; only modules this kernel has are added")
    log(f"initramfs tool: {kind}")
    log("modules: " + " ".join(mods))
    _initramfs_write_config(kind, mods)
    try:
        _rebuild_initramfs(ctx, kind, log)
    except Exception:
        _initramfs_remove_config()          # don't leave a config behind that the images were never built with
        log("The rebuild failed, so the change was rolled back.")
        raise


def _initramfs_revert(ctx: Ctx, log: Log) -> None:
    kind = ctx.distro.initramfs
    leftover_other = (is_managed(_DRACUT_CONF) and kind != "dracut") or (is_managed(_MKINITCPIO_CONF) and kind != "mkinitcpio")
    _initramfs_remove_config()
    if leftover_other and not _tools_block_present() and kind:
        log("Removed a leftover setting from an earlier run; no images needed rebuilding.")
        return
    if kind:
        _rebuild_initramfs(ctx, kind, log)


# ------------------------------------------------------------------ audio hiss

AUTOMUTE_UNIT = "/etc/systemd/system/surface-companion-automute.service"
AUTOMUTE_SCRIPT = "/usr/local/lib/surface-companion/automute.sh"


def _automute_present(ctx: Ctx) -> bool:
    if not sysfs.have("amixer"):
        return False
    cards = [d.name[4:] for d in sysfs.glob("/proc/asound/card[0-9]*")] or ["0"]
    return any(sysfs.run(["amixer", "-c", c, "sget", "Auto-Mute Mode"]).returncode == 0 for c in cards)


def _automute_script(amixer: str) -> str:
    """At start-up the sound card can appear after the unit starts (and is not always card 0), so this keeps trying
    every card for a while instead of failing once."""
    return f"""#!/bin/sh
TRIES="${{1:-60}}"
CARDS="${{SC_ASOUND:-/proc/asound}}"
n=0
while [ "$n" -lt "$TRIES" ]; do
    for c in "$CARDS"/card[0-9]*; do
        [ -e "$c" ] || continue
        "{amixer}" -c "${{c##*/card}}" sset "Auto-Mute Mode" Disabled >/dev/null 2>&1 && exit 0
    done
    n=$((n + 1))
    [ "$n" -lt "$TRIES" ] && sleep 1
done
echo "No sound card with an Auto-Mute Mode control showed up" >&2
exit 1
"""


def _automute_detect(ctx: Ctx) -> str:
    # the script is part of the fix: an install from before it (a unit that failed at boot) is "available" again,
    # which is what makes the repair job replace it
    return "applied" if is_managed(AUTOMUTE_UNIT) and is_managed(AUTOMUTE_SCRIPT) else "available"


def _automute_apply(ctx: Ctx, log: Log) -> None:
    amixer = sysfs.run(["which", "amixer"]).stdout.strip() or "/usr/bin/amixer"
    write_managed(AUTOMUTE_SCRIPT, _automute_script(amixer), 0o755)
    write_managed(AUTOMUTE_UNIT, f"""[Unit]
Description=Disable speaker auto-mute (stops hiss with headphones on Surface)
After=sound.target suspend.target hibernate.target hybrid-sleep.target

[Service]
Type=simple
ExecStart={AUTOMUTE_SCRIPT}

[Install]
WantedBy=multi-user.target suspend.target hibernate.target hybrid-sleep.target
""")
    _systemctl("daemon-reload", log=log)
    _systemctl("reset-failed", "surface-companion-automute.service", log=log, check=False)
    _systemctl("enable", "surface-companion-automute.service", log=log)
    _systemctl("restart", "surface-companion-automute.service", log=log)


def _automute_revert(ctx: Ctx, log: Log) -> None:
    _systemctl("disable", "--now", "surface-companion-automute.service", log=log, check=False)
    remove_managed(AUTOMUTE_UNIT)
    remove_managed(AUTOMUTE_SCRIPT)
    _systemctl("daemon-reload", log=log)
    for d in sysfs.glob("/proc/asound/card[0-9]*"):
        sysfs.run(["amixer", "-c", d.name[4:], "sset", "Auto-Mute Mode", "Enabled"])


# ------------------------------------------------------------------ wake sources

GPE_CONF = "/etc/modprobe.d/50-surface-companion-gpe.conf"


def _gpe_apply(ctx: Ctx, log: Log) -> None:
    write_managed(GPE_CONF, "# Closing the lid while suspended wakes the device\nblacklist surface_gpe\n")
    sysfs.run(["modprobe", "-r", "surface_gpe"])
    log("surface_gpe blacklisted")


NOWAKE_SCRIPT = "/usr/local/lib/surface-companion/disable-wake.sh"
NOWAKE_UNIT = "/etc/systemd/system/surface-companion-nowake.service"


def _nowake_apply(ctx: Ctx, log: Log) -> None:
    write_managed(NOWAKE_SCRIPT, """#!/bin/sh
# Stop the USB controller and the lid from waking the device (keys waking it in a bag, lid events).
if grep -q '^XHC.*enabled' /proc/acpi/wakeup; then echo XHC > /proc/acpi/wakeup; fi
for w in /sys/bus/acpi/devices/PNP0C0D:*/power/wakeup; do
  [ -e "$w" ] && echo disabled > "$w"
done
exit 0
""", 0o755)
    write_managed(NOWAKE_UNIT, f"""[Unit]
Description=Disable accidental wake sources on Surface
After=suspend.target hibernate.target hybrid-sleep.target

[Service]
Type=oneshot
ExecStart={NOWAKE_SCRIPT}

[Install]
WantedBy=multi-user.target suspend.target hibernate.target hybrid-sleep.target
""")
    _systemctl("daemon-reload", log=log)
    _systemctl("enable", "--now", "surface-companion-nowake.service", log=log)


def _nowake_revert(ctx: Ctx, log: Log) -> None:
    _systemctl("disable", "--now", "surface-companion-nowake.service", log=log, check=False)
    remove_managed(NOWAKE_UNIT)
    remove_managed(NOWAKE_SCRIPT)
    _systemctl("daemon-reload", log=log)
    log("Wake sources return to their defaults after the next reboot.")


# ------------------------------------------------------------------ lid wake via surface_gpe (all but Pro 4 / Pro 5)

GPE_LOAD_CONF = "/etc/modules-load.d/50-surface-companion-gpe.conf"
GPE_UDEV = "/etc/udev/rules.d/50-surface-companion-lid-wake.rules"
GPE_WAKEUP = "/sys/bus/platform/devices/surface_gpe/power/wakeup"
GPE_RULE = 'ACTION=="add", SUBSYSTEM=="platform", KERNEL=="surface_gpe", ATTR{power/wakeup}="enabled"\n'


def _has_gpe_module() -> bool:
    return bool(sysfs.run(["modinfo", "-F", "name", "surface_gpe"]).stdout.strip())


def _gpe_loaded() -> bool:
    return bool(re.search(r"^surface_gpe\s", sysfs.read("/proc/modules", "") or "", re.M)) \
        or sysfs.p("/sys/module/surface_gpe").exists()


def _gpe_blacklisted() -> bool:
    for f in sysfs.glob("/etc/modprobe.d/*.conf") + sysfs.glob("/usr/lib/modprobe.d/*.conf"):
        for ln in (sysfs.read(f, "") or "").splitlines():
            ln = ln.strip()
            if ln.startswith("#"):
                continue
            if re.match(r"blacklist\s+surface_gpe\b", ln) or re.match(r"install\s+surface_gpe\s+/bin/(false|true)\b", ln):
                return True
    return False


def _gpe_wake_detect(ctx: Ctx) -> str:
    """Applied when surface_gpe is loaded and not blacklisted, whoever arranged that. Not every kernel gives the device
    a power/wakeup file (the Surface Laptop 3 on linux-surface 7.2 does not); where it exists it must say enabled."""
    if not _gpe_loaded() or _gpe_blacklisted():
        return "available"
    flag = sysfs.read(GPE_WAKEUP)
    if flag is not None and flag != "enabled":
        return "available"
    return "applied"


def _gpe_wake_apply(ctx: Ctx, log: Log) -> None:
    if is_managed(GPE_CONF):
        raise RuntimeError("Undo “Closing the lid wakes a sleeping device” first: it blacklists surface_gpe, "
                           "which is the opposite of this fix.")
    written: list[str] = []
    try:
        write_managed(GPE_LOAD_CONF, "surface_gpe\n")
        written.append(GPE_LOAD_CONF)
        write_managed(GPE_UDEV, GPE_RULE)
        written.append(GPE_UDEV)
        sh(["modprobe", "surface_gpe"], log)
        if sysfs.p(GPE_WAKEUP).exists():
            sysfs.write(GPE_WAKEUP, "enabled")
            log("surface_gpe wakeup enabled")
        else:
            log("This kernel gives surface_gpe no power/wakeup setting; having the module loaded is what enables lid wake.")
    except Exception:
        for path in written:
            remove_managed(path)             # leave nothing half-applied
        raise


def _gpe_wake_revert(ctx: Ctx, log: Log) -> None:
    remove_managed(GPE_LOAD_CONF)
    remove_managed(GPE_UDEV)
    log("surface_gpe stays loaded until the next restart; it will no longer be forced to load.")


# ------------------------------------------------------------------ Intel PSR

PSR_ARG = "i915.enable_psr=0"


def _psr_detect(ctx: Ctx) -> str:
    return "applied" if bootloader.in_use(PSR_ARG) or bootloader.in_config(PSR_ARG) else "available"


def _psr_apply(ctx: Ctx, log: Log) -> None:
    bootloader.add(PSR_ARG, log)


def _psr_revert(ctx: Ctx, log: Log) -> None:
    bootloader.remove(PSR_ARG, log)


# ------------------------------------------------------------------ keyboard wake

KBD_SAM_RULE = "/etc/udev/rules.d/50-surface-companion-kbd-wake.rules"
KBD_USB_RULE = "/etc/udev/rules.d/50-surface-companion-kbd-wake-usb.rules"
SAM_LAPTOP_FAMILIES = ("laptop", "laptop-go", "laptop-studio")
# The Surface Book 2's keyboard base also talks through the Surface Aggregator (a Book 2 shows the same serial hub and
# wake setting), not as a USB keyboard, so the fix that works there is the Aggregator one.
SAM_KEYBOARD_FAMILIES = SAM_LAPTOP_FAMILIES + ("book",)


def _serdev_keyboard() -> str | None:
    """The serial device the Surface Aggregator hub (and so the keyboard) hangs off, found by its driver."""
    for d in sysfs.glob("/sys/bus/serial/devices/*"):
        drv = sysfs.p(d / "driver")
        if drv.exists() and os.path.basename(os.path.realpath(drv)) == "surface_serial_hub":
            return d.name
    return None


def _serdev_wakeup(dev: str) -> str:
    return f"/sys/bus/serial/devices/{dev}/power/wakeup"


def _kbd_sam_detect(ctx: Ctx) -> str:
    dev = _serdev_keyboard()
    return "applied" if dev and sysfs.read(_serdev_wakeup(dev)) == "enabled" else "available"


def _kbd_sam_apply(ctx: Ctx, log: Log) -> None:
    dev = _serdev_keyboard()
    if not dev:
        raise RuntimeError("No Surface Aggregator serial device was found")
    if not sysfs.p(_serdev_wakeup(dev)).exists():
        raise RuntimeError(f"{dev} has no power/wakeup setting on this kernel")
    write_managed(KBD_SAM_RULE, f'ACTION=="add", SUBSYSTEM=="serial", KERNEL=="{dev}", ATTR{{power/wakeup}}="enabled"\n')
    try:
        sysfs.write(_serdev_wakeup(dev), "enabled")
    except OSError:
        remove_managed(KBD_SAM_RULE)
        raise
    log(f"keyboard wake enabled on {dev}")


def _kbd_sam_revert(ctx: Ctx, log: Log) -> None:
    dev = _serdev_keyboard()
    if not is_managed(KBD_SAM_RULE):
        if dev and sysfs.read(_serdev_wakeup(dev)) == "enabled":
            raise RuntimeError("Keyboard wake was turned on by something other than this app (for example a udev "
                               "rule you wrote). Remove that instead.")
        return
    remove_managed(KBD_SAM_RULE)
    if dev and sysfs.p(_serdev_wakeup(dev)).exists():
        sysfs.write(_serdev_wakeup(dev), "disabled")


# ------------------------------------------------------------------ battery and charger events waking s2idle

SAM_NOWAKE_RULE = "/etc/udev/rules.d/99-surface-sam-nowake.rules"
SAM_DRIVER_DIR = "/sys/bus/serial/drivers/surface_serial_hub"
SAM_NOWAKE_LINE = ('ACTION=="add|bind", SUBSYSTEM=="serial", DRIVER=="surface_serial_hub", '
                   'ATTR{power/wakeup}="disabled"\n')


def _sam_wakeups() -> list[str]:
    """power/wakeup of every device bound to the Surface Aggregator serial hub driver, found through the driver
    directory (the device is usually serial0-0, but that name isn't guaranteed)."""
    out = []
    for e in sysfs.glob(SAM_DRIVER_DIR + "/*"):
        if e.name in ("bind", "unbind", "uevent", "module", "new_id", "remove_id"):
            continue
        w = e / "power/wakeup"
        if sysfs.p(w).exists():
            out.append(str(w))
    return out


def _sam_live() -> list[str]:
    return [sysfs.read(w, "") or "" for w in _sam_wakeups()]


def _sam_rule_files() -> list[str]:
    """Any udev rule that keeps the SAM device's wakeup off: ours, or one you wrote (matched by driver or name)."""
    found = []
    names = {sysfs.p(w).parent.parent.name for w in _sam_wakeups()}
    for f in sysfs.glob("/etc/udev/rules.d/*.rules"):
        txt = sysfs.read(f, "") or ""
        for ln in txt.splitlines():
            if ln.lstrip().startswith("#"):
                continue
            targets = "surface_serial_hub" in ln or any(f'KERNEL=="{n}"' in ln for n in names)
            if 'ATTR{power/wakeup}="disabled"' in ln and targets:
                found.append("/etc/udev/rules.d/" + f.name)
                break
    return found


def _sam_nowake_detect(ctx: Ctx) -> str:
    live = _sam_live()
    return "applied" if live and all(v == "disabled" for v in live) and _sam_rule_files() else "available"


def _sam_nowake_note(ctx: Ctx) -> str:
    live, rules = _sam_live(), _sam_rule_files()
    off = bool(live) and all(v == "disabled" for v in live)
    where = ", ".join(rules)
    if off and rules:
        return f"Wake from the Surface Aggregator is off now and kept off at boot by {where}."
    if rules and not off:
        return (f"Mismatch: {where} should keep wake off, but it is on right now (power/wakeup = "
                f"{', '.join(live) or 'unknown'}). Apply to turn it off now.")
    if off:
        return ("Mismatch: wake is off right now, but no udev rule keeps it off, so it comes back after a restart. "
                "Apply to add the rule.")
    return ""


def _sam_nowake_undo_hint(ctx: Ctx) -> str:
    """When the wake is kept off by a rule this app didn't write, undoing the fix here won't help: say which file."""
    if is_managed(SAM_NOWAKE_RULE):
        return ""
    others = [f for f in _sam_rule_files() if f != SAM_NOWAKE_RULE]
    if not others:
        return ""
    return (f"Wake is kept off by {', '.join(others)}, which this app didn't write. Remove that file and restart "
            "if you want keyboard wake instead.")


def _sam_set(value: str, log: Log) -> None:
    paths = _sam_wakeups()
    if not paths:
        raise RuntimeError("No device is bound to the surface_serial_hub driver")
    for w in paths:
        sysfs.write(w, value)
        log(f"{w}: {value}")


def _sam_nowake_apply(ctx: Ctx, log: Log) -> None:
    if not _sam_wakeups():
        raise RuntimeError("No device is bound to the surface_serial_hub driver, or it has no power/wakeup setting")
    if is_managed(KBD_SAM_RULE):                     # the keyboard-wake fix's rule would turn wake back on at boot
        remove_managed(KBD_SAM_RULE)
        log(f"removed {KBD_SAM_RULE} (keyboard wake), which turns the same wake source on")
    write_managed(SAM_NOWAKE_RULE, SAM_NOWAKE_LINE)
    try:
        _sam_set("disabled", log)
        sh(["udevadm", "control", "--reload"], log)
    except Exception:
        remove_managed(SAM_NOWAKE_RULE)
        try:
            _sam_set("enabled", log)
        except Exception:  # noqa: BLE001 - report the first error
            pass
        raise


def _sam_nowake_revert(ctx: Ctx, log: Log) -> None:
    if sysfs.p(SAM_NOWAKE_RULE).exists() and not is_managed(SAM_NOWAKE_RULE):
        raise RuntimeError(f"{SAM_NOWAKE_RULE} wasn't written by this app; remove it yourself")
    remove_managed(SAM_NOWAKE_RULE)
    _sam_set("enabled", log)
    sh(["udevadm", "control", "--reload"], log)
    others = [f for f in _sam_rule_files() if f != SAM_NOWAKE_RULE]
    if others:
        log("note: " + ", ".join(others) + " will turn wake off again at the next boot; remove it if you want wake on")


def _usb_keyboard() -> dict | None:
    """A Microsoft USB device that has a HID keyboard interface and is built in (the Surface Book 2 keyboard base)."""
    for iface in sysfs.glob("/sys/bus/usb/devices/*:*"):
        if sysfs.read(iface / "bInterfaceClass") != "03" or sysfs.read(iface / "bInterfaceProtocol") != "01":
            continue
        dev = iface.name.split(":")[0]
        base = f"/sys/bus/usb/devices/{dev}"
        vid = (sysfs.read(f"{base}/idVendor", "") or "").lower()
        if vid != "045e" or sysfs.read(f"{base}/removable") == "removable":
            continue
        if sysfs.p(f"{base}/power/wakeup").exists():
            return {"dev": dev, "vid": vid, "pid": (sysfs.read(f"{base}/idProduct", "") or "").lower(),
                    "wake": f"{base}/power/wakeup"}
    return None


def _kbd_usb_detect(ctx: Ctx) -> str:
    k = _usb_keyboard()
    return "applied" if k and sysfs.read(k["wake"]) == "enabled" else "available"


def _kbd_usb_apply(ctx: Ctx, log: Log) -> None:
    k = _usb_keyboard()
    if not k:
        raise RuntimeError("The keyboard base was not found. Attach the keyboard and try again.")
    write_managed(KBD_USB_RULE, 'ACTION=="add", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", '
                                f'ATTR{{idVendor}}=="{k["vid"]}", ATTR{{idProduct}}=="{k["pid"]}", ATTR{{power/wakeup}}="enabled"\n')
    try:
        sysfs.write(k["wake"], "enabled")
    except OSError:
        remove_managed(KBD_USB_RULE)
        raise
    log(f"keyboard wake enabled on USB device {k['dev']} ({k['vid']}:{k['pid']})")


def _kbd_usb_revert(ctx: Ctx, log: Log) -> None:
    k = _usb_keyboard()
    if not is_managed(KBD_USB_RULE):
        if k and sysfs.read(k["wake"]) == "enabled":
            raise RuntimeError("Keyboard wake was turned on by something other than this app (for example a udev "
                               "rule you wrote). Remove that instead.")
        return
    remove_managed(KBD_USB_RULE)
    if k:
        sysfs.write(k["wake"], "disabled")


# ------------------------------------------------------------------ wifi

NM_CONF = "/etc/NetworkManager/conf.d/99-surface-companion.conf"


def _wifi_apply(ctx: Ctx, log: Log) -> None:
    write_managed(NM_CONF, "[connection]\nwifi.powersave = 2\n\n[device]\nwifi.scan-rand-mac-address=false\n")
    _systemctl("reload", "NetworkManager", log=log)


def _wifi_revert(ctx: Ctx, log: Log) -> None:
    remove_managed(NM_CONF)
    _systemctl("reload", "NetworkManager", log=log)


def _marvell(ctx: Ctx) -> bool:
    mods = sysfs.read("/proc/modules", "") or ""
    return ctx.dev.model_in(MARVELL_MODELS) or "mwifiex_pcie" in mods


# ------------------------------------------------------------------ reboot=pci

def _pci_apply(ctx: Ctx, log: Log) -> None:
    bootloader.add("reboot=pci", log)


def _pci_revert(ctx: Ctx, log: Log) -> None:
    bootloader.remove("reboot=pci", log)


def _has_touchpad() -> bool:
    return "touchpad" in (sysfs.read("/proc/bus/input/devices", "") or "").lower()


def _flat_pads() -> bool:
    """There are touchpads and none of them reports pressure, so pressure settings cannot do anything."""
    found = hwtouchpad.pads()
    return bool(found) and not any(p["pressure"] for p in found)


_TP = models.quirk_fix("touchpad-pressure", """
[Surface Companion touchpad pressure]
MatchName=*Microsoft Surface*Touchpad*
MatchUdevType=touchpad
AttrPressureRange=10:6
AttrPalmPressureThreshold=500
""")


# ------------------------------------------------------------------ GNOME right click (user scope)

TOUCHPAD = ["org.gnome.desktop.peripherals.touchpad", "click-method"]


def _gnome(ctx: Ctx) -> bool:
    return sysfs.have("gsettings") and "gnome" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()


def _gnome_detect(ctx: Ctx) -> str:
    return "applied" if "areas" in sysfs.run(["gsettings", "get", *TOUCHPAD]).stdout else "available"


def _gnome_apply(ctx: Ctx, log: Log) -> None:
    sh(["gsettings", "set", *TOUCHPAD, "areas"], log)


def _gnome_revert(ctx: Ctx, log: Log) -> None:
    sh(["gsettings", "set", *TOUCHPAD, "fingers"], log)


# ------------------------------------------------------------------ thermald model configuration

THERMAL_DIR = "/etc/thermald"
THERMAL_MANIFEST = THERMAL_DIR + "/.surface-companion"
THERMAL_DROPIN = "/etc/systemd/system/thermald.service.d/50-surface-companion.conf"
# Only models linux-surface has written a config for. Everything else is left to the limits in the machine's own
# firmware, which current thermald reads by itself; a config tuned for other hardware throttles far too early.
THERMAL_MODELS = {
    "Surface Laptop": "surface_laptop_1", "Surface Laptop Go": "surface_laptop_go_1",
    "Surface Laptop Go 2": "surface_laptop_go_2", "Surface Pro 5": "surface_pro_5", "Surface Pro 7": "surface_pro_7",
    "Surface Laptop 4": "surface_laptop_4a",
}


def _thermal_dir(ctx: Ctx) -> str | None:
    """The folder under contrib/thermald for this exact model, or None when there is none."""
    dev = ctx.dev
    if dev.model == "Surface Pro" and dev.is_pro_4_or_5 and dev.sku.endswith(("_1796", "_1807")):
        return "surface_pro_5"
    for model, folder in THERMAL_MODELS.items():
        if dev.model_in((model,)):
            if model == "Surface Laptop 4" and dev.cpu_vendor != "amd":
                return None
            return folder
    return None


def _thermal_applies(ctx: Ctx) -> bool:
    if sysfs.p(THERMAL_MANIFEST).exists():       # so one applied earlier, even wrongly, can still be undone
        return ctx.dev.is_surface
    return ctx.dev.is_surface and _thermal_dir(ctx) is not None and sysfs.have("thermald")


def _thermal_note(ctx: Ctx) -> str:
    if sysfs.p(THERMAL_MANIFEST).exists() and _thermal_dir(ctx) is None:
        return ("This config was written for a different model and can slow your Surface down much earlier than "
                "needed. Undo it to use your machine's own limits.")
    return ""


def _thermal_apply(ctx: Ctx, log: Log) -> None:
    sub = _thermal_dir(ctx)
    if sub is None:
        raise RuntimeError("linux-surface has no thermald config for this model; its own firmware limits are used")
    base = RAW + "contrib/thermald/" + sub + "/"
    saved = []
    sysfs.p(THERMAL_DIR).mkdir(parents=True, exist_ok=True)
    for name in ("thermal-conf.xml", "thermal-cpu-cdev-order.xml"):
        for url in (base + name, RAW + "contrib/thermald/" + name):
            try:
                with urllib.request.urlopen(url, timeout=30) as r:
                    data = r.read()
                break
            except OSError:
                data = None
        if data is None:
            log(f"{name}: not available upstream, skipped")
            continue
        dest = sysfs.p(f"{THERMAL_DIR}/{name}")
        if dest.exists() and not (sysfs.p(THERMAL_MANIFEST).exists() and name in (sysfs.read(THERMAL_MANIFEST) or "")):
            dest.rename(str(dest) + ".before-surface-companion")
            log(f"existing {name} kept as {name}.before-surface-companion")
        dest.write_bytes(data)
        saved.append(name)
        log(f"installed {name} from {url}")
    sysfs.p(THERMAL_MANIFEST).write_text("\n".join(saved) + "\n")
    # Newer thermald loads the OEM config from ACPI with --adaptive and ignores ours.
    show = sysfs.run(["systemctl", "show", "-p", "ExecStart", "--value", "thermald.service"]).stdout
    m = re.search(r"argv\[\]=([^;]*?)\s*;", show)
    if m and "--adaptive" in m.group(1):
        cmd = m.group(1).replace("--adaptive", "").strip()
        sysfs.p(THERMAL_DROPIN).parent.mkdir(parents=True, exist_ok=True)
        write_managed(THERMAL_DROPIN, f"[Service]\nExecStart=\nExecStart={cmd}\n")
        log("removed --adaptive from the thermald service so the manual configuration is used")
    _systemctl("daemon-reload", log=log)
    _systemctl("enable", "--now", "thermald.service", log=log, check=False)
    _systemctl("restart", "thermald.service", log=log, check=False)


def _thermal_revert(ctx: Ctx, log: Log) -> None:
    names = (sysfs.read(THERMAL_MANIFEST, "") or "").split()
    for n in names:
        dest = sysfs.p(f"{THERMAL_DIR}/{n}")
        dest.unlink(missing_ok=True)
        bak = sysfs.p(f"{THERMAL_DIR}/{n}.before-surface-companion")
        if bak.exists():
            bak.rename(dest)
    sysfs.p(THERMAL_MANIFEST).unlink(missing_ok=True)
    remove_managed(THERMAL_DROPIN)
    _systemctl("daemon-reload", log=log)
    _systemctl("restart", "thermald.service", log=log, check=False)


def _thermal_detect(ctx: Ctx) -> str:
    return "applied" if sysfs.p(THERMAL_MANIFEST).exists() else "available"


# ------------------------------------------------------------------ IPU3 firmware

def _ipu3(ctx: Ctx) -> bool:
    return hwcamera.lookup(ctx.dev.model)[0] == "IPU3"


def _ipu3_have(ctx: Ctx) -> bool:
    return any(sysfs.p(f).exists() for f in hwcamera.FW)


def _ipu3_apply(ctx: Ctx, log: Log) -> None:
    d = ctx.distro
    if d.family == "debian" and d.id == "ubuntu":
        sh(["apt-get", "install", "-y", "linux-firmware"], log, 900)
    elif d.family == "debian":
        sh(["apt-get", "install", "-y", "firmware-misc-nonfree"], log, 900)
        src = next(iter(sysfs.glob("/lib/firmware/**/irci_irci_ecr-master_20161208_0213_20170112_1500.bin")), None)
        if src and not _ipu3_have(ctx):
            sysfs.p("/lib/firmware/intel").mkdir(parents=True, exist_ok=True)
            sysfs.p("/lib/firmware/intel/ipu3-fw.bin").symlink_to(src)
            log(f"linked {src} as /lib/firmware/intel/ipu3-fw.bin")
    elif d.family == "fedora":
        sh(["dnf", "install", "-y", "intel-vsc-firmware"], log, 900)
    elif d.family == "arch":
        sh(["pacman", "-S", "--needed", "--noconfirm", "linux-firmware-intel"], log, 900)
    else:
        raise RuntimeError("Install the IPU3 firmware (ipu3-fw.bin) for your distribution")


# ------------------------------------------------------------------ camera access: the video group

VIDEO_ADDED = "/var/lib/surface-companion/video-group-added"      # who this app added, so Undo never removes anyone else


def _desktop_users() -> list[str]:
    return _planner.active_session_users()


def _video_status() -> dict:
    return hwcamera.video_group(_desktop_users())


def _video_added() -> list[str]:
    txt = sysfs.read(VIDEO_ADDED, "") or ""
    return [ln.strip() for ln in txt.splitlines() if ln.strip() and not ln.startswith("#")]


def _video_detect(ctx: Ctx) -> str:
    return "applied" if _video_status()["in_group"] else "available"


def _video_note(ctx: Ctx) -> str:
    v = _video_status()
    if v["user"] is None:
        who = ", ".join(v["users"]) or "nobody"
        return f"Can't tell which user to change (logged in: {who}). Log in as just that person and try again."
    return f"Adds {v['user']} to the video group. Log out and back in afterwards for it to take effect."


def _video_apply(ctx: Ctx, log: Log) -> None:
    v = _video_status()
    if v["user"] is None:
        raise RuntimeError(_video_note(ctx))
    if v["in_group"]:
        log(f"{v['user']} is already in the video group; nothing to do")
        return
    sh(["usermod", "-aG", "video", v["user"]], log)
    added = _video_added()
    if v["user"] not in added:
        added.append(v["user"])
    write_managed(VIDEO_ADDED, "\n".join(added) + "\n")
    log("Log out and back in for the new group to apply.")


def _video_revert(ctx: Ctx, log: Log) -> None:
    v = _video_status()
    if v["user"] is None:
        raise RuntimeError(_video_note(ctx))
    added = _video_added()
    if v["user"] not in added:
        raise RuntimeError(f"{v['user']} was in the video group before this app, or was added some other way, so it "
                           "is left alone.")
    if v["in_group"]:
        sh(["gpasswd", "-d", v["user"], "video"], log)
    added = [u for u in added if u != v["user"]]
    if added:
        write_managed(VIDEO_ADDED, "\n".join(added) + "\n")
    else:
        remove_managed(VIDEO_ADDED)
    log("Log out and back in for the change to apply.")


# ------------------------------------------------------------------ the catalogue

def _marvell_fw_detect(c: Ctx) -> str:
    if sysfs.run(["pacman", "-Q", "linux-firmware-marvell"]).returncode == 0:
        return "applied"
    return "available" if sysfs.run(["pacman", "-Si", "linux-firmware-marvell"]).returncode == 0 else "not-needed"


def _marvell_fw_apply(c: Ctx, log: Log) -> None:
    sh(["pacman", "-S", "--needed", "--noconfirm", "linux-firmware-marvell"], log)


_PALM = models.file_fix("/etc/iptsd.d/60-surface-companion-palm-rejection.conf",
                        "[Touchscreen]\nDisableOnPalm = true\nDisableOnStylus = true\n",
                        after_apply=models.restart_iptsd, after_revert=models.restart_iptsd)


def build() -> list[Fix]:
    surface = lambda c: c.dev.is_surface   # noqa: E731
    return [
        Fix("initramfs-input", "Keyboard at the disk-unlock screen",
            "Adds the Surface keyboard drivers to the initramfs so you can type your disk-encryption passphrase "
            "on the built-in keyboard.",
            "Boot", WIKI + "Disk-Encryption", "optional",
            applies=lambda c: surface(c) and bool(c.distro.initramfs),
            detect=_initramfs_detect, apply=_initramfs_apply, revert=_initramfs_revert,
            recommend=_encrypted, note=_initramfs_note),
        Fix("reboot-pci", "Reboot hangs at the Surface logo",
            "Adds reboot=pci to the kernel command line.",
            "Boot", WIKI + "Surface-Laptop-3", "recommended",
            applies=lambda c: c.dev.model_in(REBOOT_PCI_MODELS) and bootloader.can_manage(),
            detect=lambda c: "applied" if bootloader.in_use("reboot=pci") or bootloader.in_config("reboot=pci")
            else "available",
            apply=_pci_apply, revert=_pci_revert, reboot=True),
        Fix("psr-off", "Screen stays black after waking (Intel PSR)",
            "Adds i915.enable_psr=0 to the kernel command line, which turns off Intel Panel Self Refresh. It costs a "
            "little battery. Found by hand-testing on a Surface Laptop 3 (linux-surface 7.2.15); the wiki recommends "
            "the same setting for other Surface models with different symptoms.",
            "Graphics", WIKI + "Surface-Laptop-Go", "optional",
            applies=lambda c: surface(c) and c.dev.cpu_vendor == "intel" and bootloader.can_manage(),
            detect=_psr_detect, apply=_psr_apply, revert=_psr_revert,
            recommend=lambda c: c.dev.cpu_vendor == "intel" and c.dev.model_in(("Surface Laptop 3",)), reboot=True),
        Fix("video-group", "Camera access: add your user to the video group",
            "Some camera programs and libcamera need your user to be in the video group. Adds the person logged in "
            "to it. Applies after you log out and back in.",
            "Camera", WIKI + "Camera-Support", "optional",
            applies=lambda c: surface(c) and bool(sysfs.glob("/sys/class/video4linux/video*")) and hwcamera.video_group_exists(),
            detect=_video_detect, apply=_video_apply, revert=_video_revert, note=_video_note),
        Fix("virtualcam", "Virtual camera for apps that don't support libcamera",
            "Shares a Surface camera as an ordinary webcam (/dev/video42) through v4l2loopback and GStreamer, so "
            "programs that don't know libcamera can use it. Pick the camera first; start and stop it from the Cameras "
            "page. Needs libcamera and, on Fedora, RPM Fusion.",
            "Camera", WIKI + "Camera-Support", "optional",
            applies=lambda c: surface(c) and _ipu3(c) and virtualcam.available(c),
            detect=virtualcam.detect, apply=virtualcam.apply, revert=virtualcam.revert, note=virtualcam.note,
            choices=virtualcam.choices),
        Fix("firefox-pipewire-camera", "Firefox can't see the camera",
            "Firefox only uses libcamera cameras through PipeWire, and that is switched off by default. Shown when "
            "libcamera is installed on a model whose camera needs it.",
            "Camera", WIKI + "Camera-Support", "advisory",
            applies=lambda c: surface(c) and _ipu3(c) and hwcamera.libcamera_installed(),
            detect=lambda c: "available",
            note=lambda c: "" if hwcamera.pipewire_libcamera_installed() else
            "The PipeWire libcamera plugin isn't installed yet (pipewire-libcamera on Debian and Ubuntu, "
            "pipewire-plugin-libcamera on Fedora). Install it first; without it this setting does nothing.",
            steps="In Firefox 116 or newer, open about:config, set media.webrtc.camera.allow-pipewire to true, and "
                  "restart Firefox. It needs the PipeWire libcamera plugin."),
        Fix("audio-automute", "Hiss from speakers with headphones plugged in",
            "Disables the audio chip's Auto-Mute Mode, which causes hiss on many Surface models.",
            "Audio", WIKI + "Known-Issues-and-FAQ", "optional",
            applies=lambda c: surface(c) and (_automute_present(c) or is_managed(AUTOMUTE_UNIT)),
            detect=_automute_detect, apply=_automute_apply, revert=_automute_revert),
        Fix("gpe-lid", "Closing the lid wakes a sleeping device",
            "Blacklists the surface_gpe module. Needed on Surface Pro 4 and 5. Lid events may stop being "
            "reported on other models.",
            "Sleep", WIKI + "Known-Issues-and-FAQ", "optional",
            # shown on Pro 4/5; and anywhere it is already applied, so it can still be undone
            applies=lambda c: surface(c) and _has_gpe_module() and (c.dev.is_pro_4_or_5 or is_managed(GPE_CONF)),
            detect=_file_state(GPE_CONF), apply=_gpe_apply, revert=lambda c, l: remove_managed(GPE_CONF),
            recommend=lambda c: c.dev.is_pro_4_or_5, reboot=True, conflicts=("gpe-lid-wake",),
            note=lambda c: "" if c.dev.is_pro_4_or_5 else
            "This model is not a Surface Pro 4 or 5, so this fix can stop the lid from waking the device. "
            "Undo it unless you know you need it."),
        Fix("gpe-lid-wake", "Opening the lid doesn't wake the device",
            "Makes sure the surface_gpe module is loaded at every boot (and its wakeup flag is on where the kernel "
            "has one), which is what lets the lid wake a sleeping Surface. Found by hand-testing on a Surface "
            "Laptop 3 (linux-surface 7.2.15); the wiki only covers the opposite problem on Pro 4 and 5.",
            "Sleep", WIKI + "Known-Issues-and-FAQ", "optional",
            applies=lambda c: surface(c) and _has_gpe_module() and not c.dev.is_pro_4_or_5,
            detect=_gpe_wake_detect, apply=_gpe_wake_apply, revert=_gpe_wake_revert,
            recommend=lambda c: c.dev.model_in(("Surface Laptop", "Surface Laptop 2", "Surface Laptop 3", "Surface Book 2",
                                                "Surface Book 3", "Surface Pro 6", "Surface Pro 7")),
            conflicts=("gpe-lid",)),
        Fix("kbd-wake-sam", "Keyboard doesn't wake the device",
            "Lets a key press wake the device by turning on wake-up for the Surface Aggregator serial device the "
            "built-in keyboard is attached to. Battery and charger updates come through the same device, so they "
            "will wake it from sleep too, often every few minutes. Found by hand-testing on a Surface Laptop 3 "
            "(linux-surface 7.2.15); not documented in the wiki.",
            "Sleep", WIKI + "Known-Issues-and-FAQ", "optional",
            applies=lambda c: surface(c) and c.dev.family in SAM_KEYBOARD_FAMILIES and _serdev_keyboard() is not None,
            detect=_kbd_sam_detect, apply=_kbd_sam_apply, revert=_kbd_sam_revert, conflicts=("sam-nowake",)),
        Fix("sam-nowake", "Prevent battery/charger wakeups during sleep",
            "Stops battery and charger updates from waking the device during sleep. Keyboard and touchpad won't wake "
            "it either; opening the lid and the power button still will. Diagnosed on a Surface Laptop 3: the Surface "
            "Aggregator's battery and charger events fire its wake interrupt and end s2idle every few minutes.",
            "Sleep", WIKI + "Known-Issues-and-FAQ", "optional",
            applies=lambda c: surface(c) and bool(_sam_wakeups()),
            detect=_sam_nowake_detect, apply=_sam_nowake_apply, revert=_sam_nowake_revert, note=_sam_nowake_note,
            undo_hint=_sam_nowake_undo_hint),
        Fix("kbd-wake-usb", "Keyboard doesn't wake the device (Surface Book keyboard base)",
            "UNTESTED. Lets a key press wake the device by turning on wake-up for the USB keyboard in the Surface Book's "
            "base. Written from how the hardware is described, not tried on a Surface Book: only apply it if you are "
            "happy to undo it.",
            "Sleep", WIKI + "Surface-Book-2", "optional",
            applies=lambda c: surface(c) and c.dev.model_in(("Surface Book 2", "Surface Book 3")) and _usb_keyboard() is not None,
            detect=_kbd_usb_detect, apply=_kbd_usb_apply, revert=_kbd_usb_revert,
            note=lambda c: "" if _usb_keyboard() else "The keyboard base wasn't found; attach it before applying."),
        Fix("no-wake", "Device wakes up in a bag",
            "Stops the USB controller and lid from waking the device. Wake it with the power button instead.",
            "Sleep", WIKI + "Known-Issues-and-FAQ", "optional",
            applies=lambda c: surface(c) and sysfs.p("/proc/acpi/wakeup").exists() and sysfs.have("systemctl"),
            detect=lambda c: "applied" if (is_managed(NOWAKE_UNIT) and (sysfs.read(NOWAKE_SCRIPT, "") or "").startswith("#!"))
            else "available", apply=_nowake_apply, revert=_nowake_revert,
            recommend=lambda c: c.dev.family == "go"),
        Fix("wifi-powersave", "Wi-Fi drops (Marvell 88W8897 cards)",
            "Turns off Wi-Fi power saving and MAC randomisation while scanning in NetworkManager. "
            "Reported to help on some devices, not all.",
            "Wi-Fi", WIKI + "Marvell-88W8897-quirks", "optional",
            applies=lambda c: surface(c) and _marvell(c) and sysfs.p("/etc/NetworkManager").is_dir(),
            detect=_file_state(NM_CONF), apply=_wifi_apply, revert=_wifi_revert),
        Fix("gnome-rightclick", "Right-click on the Type Cover (GNOME)",
            "Switches the touchpad to click areas so the bottom-right corner is a right-click.",
            "Input", WIKI + "Known-Issues-and-FAQ", "optional", scope="user",
            applies=lambda c: surface(c) and _gnome(c),
            detect=_gnome_detect, apply=_gnome_apply, revert=_gnome_revert),
        Fix("touchpad-pressure", "Touchpad misses touches, or ignores a touch while you press (libinput)",
            "Tells libinput to treat lighter contact as a touch and to stop reading a firm press as a palm, for every "
            "Surface touchpad that reports pressure. A press is then no longer dropped because the finger pressing "
            "it looked like a palm. Adds a block to /etc/libinput/local-overrides.quirks; log out and back in "
            "afterwards. Untested on hardware: the values are a starting point, so say if it helps or makes palms "
            "register. The touchpad click test on the System test page shows where a missed click is lost.",
            "Input", "https://wayland.freedesktop.org/libinput/doc/latest/device-quirks.html", "optional",
            # not offered where it cannot work, but still listed there if it was applied, so it can be undone
            applies=lambda c: (surface(c) and not c.dev.model_in(models.SLS1) and _has_touchpad()
                               and (not _flat_pads() or _TP[0](c) == "applied")),
            note=lambda c: ("This touchpad doesn't report pressure, so this does nothing here. You can undo it."
                            if _flat_pads() else ""),
            detect=_TP[0], apply=_TP[1], revert=_TP[2]),
        Fix("thermald-config", "CPU throttles hard when hot",
            "Installs the linux-surface thermald configuration written for this model, so the CPU slows gently "
            "before the hardware slows it hard.",
            "Thermals", WIKI + "Thermald-setup-and-configuration", "optional",
            applies=_thermal_applies, note=_thermal_note,
            detect=_thermal_detect, apply=_thermal_apply, revert=_thermal_revert),
        Fix("fedora-default-kernel", "Fedora boots the wrong kernel after updates",
            "A Fedora kernel update can become the default and boot instead of the linux-surface kernel. The "
            "linux-surface watchdog watches /boot and sets the surface kernel back as the default.",
            "Boot", general.WIKI_SETUP, "recommended",
            applies=lambda c: surface(c) and general.watchdog_applies(c),
            detect=general.watchdog_detect, apply=general.watchdog_apply, revert=general.watchdog_revert),
        Fix("power-profiles", "Performance when plugged in, balanced on battery",
            "Switches the power profile by itself when the charger is plugged in or pulled out, for every user and "
            "desktop.", "Power", WIKI + "Supported-Devices-and-Features", "recommended",
            applies=lambda c: surface(c) and baseset.profiles_applies(c), detect=baseset.profiles_detect,
            apply=baseset.profiles_apply, revert=baseset.profiles_revert, preview=baseset.profiles_preview,
            note=baseset.profiles_note),
        Fix("grub-default", "Start the Surface kernel by default",
            "Keeps the newest linux-surface kernel first in the boot menu, so a distribution kernel update can't "
            "take its place.", "Boot", general.WIKI_SETUP, "recommended",
            applies=lambda c: surface(c) and baseset.grub_applies(c), detect=baseset.grub_detect,
            apply=baseset.grub_apply, revert=baseset.grub_revert, preview=baseset.grub_preview),
        Fix("platform-profile-driver", "Performance modes are switched off",
            "A file on this computer stops the Surface performance-mode driver from loading. This takes that line "
            "out (undo puts it back).", "Power", WIKI + "Supported-Devices-and-Features", "optional",
            applies=lambda c: surface(c) and baseset.blocked_applies(c), detect=baseset.blocked_detect,
            apply=baseset.blocked_apply, revert=baseset.blocked_revert),
        Fix("book-modules", "Load the Surface Book detach and GPU drivers",
            "Makes sure surface_aggregator, surface_dtx and surface_hotplug are loaded: detaching and the NVIDIA GPU "
            "need them.", "Surface Book", general.WIKI_SETUP, "recommended",
            applies=lambda c: surface(c) and baseset.book_applies(c), detect=baseset.book_detect,
            apply=baseset.book_apply, revert=baseset.book_revert, note=baseset.book_note),
        Fix("steam-nvidia", "Run Steam on the NVIDIA GPU",
            "Starts Steam, and so every game in it, on the NVIDIA GPU without per-game launch options.", "Graphics",
            steam.WIKI, "recommended", applies=lambda c: surface(c) and steam.system_applies(c),
            detect=steam.system_detect, apply=steam.system_apply, revert=steam.system_revert,
            preview=steam.system_preview),
        Fix("steam-nvidia-login", "Keep Steam from starting on the wrong GPU at login",
            "Steam's own start-at-login entry would skip the NVIDIA setting, so it is switched off.", "Graphics",
            steam.WIKI, "recommended", applies=lambda c: surface(c) and steam.user_applies(c),
            detect=steam.user_detect, apply=steam.user_apply, revert=steam.user_revert, scope="user"),
        Fix("gamescope-install", "Install gamescope (for upscaling in Steam)",
            "gamescope is the window that lets Steam games render small and be scaled up with FSR.", "Graphics",
            steam.WIKI, "optional", applies=lambda c: surface(c) and steam.gamescope_missing_applies(c),
            detect=steam.gamescope_missing_detect, apply=steam.gamescope_install),
        Fix("steam-gamescope", "Start Steam games in gamescope (FSR for every game)",
            "Every Steam game starts inside gamescope and is scaled up to the screen's own resolution; Steam itself "
            "stays a normal window. Pick the game resolution and the scaler on the Cores & graphics page.",
            "Graphics", steam.WIKI, "optional", applies=lambda c: surface(c) and steam.gamescope_applies(c),
            detect=steam.gamescope_detect, apply=steam.gamescope_apply, revert=steam.gamescope_revert,
            preview=steam.gamescope_preview, scope="user"),
        Fix("nvidia-working", "The NVIDIA driver is installed but not working",
            "nvidia-smi can't use the GPU.", "Graphics", steam.WIKI, "advisory",
            applies=lambda c: surface(c) and steam.broken_applies(c), detect=lambda c: "available",
            note=steam.broken_note),
        Fix("base-packages", "CPU microcode and firmware packages",
            "The wiki asks every install to have the CPU microcode and linux-firmware packages for security "
            "and hardware fixes.",
            "Packages", general.WIKI_SETUP, "recommended",
            applies=lambda c: surface(c) and bool(general.base_packages(c)),
            detect=general.base_detect, apply=general.base_apply, note=general.base_note, reboot=True),
        Fix("book-dtx", "Surface Book detach daemon on for everyone",
            "Installs surface-dtx-daemon if needed and enables it, plus its per-user helper for every account "
            "(including ones made later), so detaching the screen is fast and safe.",
            "Surface Book", WIKI + "Surface-Book-2", "recommended",
            applies=lambda c: c.dev.model_in(("Surface Book 2", "Surface Book 3")) and
            (_planner.dtx_installed() or _planner.repo_present(c.distro)),
            detect=general.dtx_detect, apply=general.dtx_apply, revert=general.dtx_revert),
        Fix("zram-swap", "Compressed swap in memory (zram)",
            "Sets up zram, a compressed swap area in RAM that keeps the system responsive when memory runs low, sized "
            "for this device: all of RAM up to 8 GB, half from 8 to 16 GB, a quarter (at most 8 GB) above that. Adds a "
            "small swap file behind it when there is no disk swap. Systems that already have zram are left alone.",
            "Memory", "https://github.com/systemd/zram-generator", "recommended",
            applies=lambda c: surface(c) and memory.zram_applies(c),
            detect=memory.zram_detect, apply=memory.zram_apply, revert=memory.zram_revert, note=memory.zram_note),
        Fix("oom-guard", "Don't freeze when memory is full",
            "Installs and switches on earlyoom. When memory and compressed memory are both nearly full it closes the "
            "program using the most, instead of the whole computer locking up. Left alone where earlyoom or "
            "systemd-oomd already does this.",
            "Memory", "https://github.com/rfjakob/earlyoom", "optional",
            applies=lambda c: surface(c) and memory.guard_applies(c), recommend=lambda c: memory.ram_bytes() < 9 * memory.GiB,
            detect=memory.guard_detect, apply=memory.guard_apply, revert=memory.guard_revert, note=memory.guard_note),
        Fix("hibernate-swap", "Set up hibernation",
            "Creates a swap file as large as RAM, adds resume= and resume_offset= to the kernel command line and "
            "makes the initramfs resume from it, so Hibernate works. Useful where sleep drains the battery (for "
            "example the Surface Book 2). Doesn't work while Secure Boot keeps the kernel in lockdown.",
            "Power", WIKI + "Surface-Book-2", "optional",
            applies=lambda c: surface(c) and memory.hibernate_applies(c),
            detect=memory.hibernate_detect, apply=memory.hibernate_apply, revert=memory.hibernate_revert,
            note=memory.hibernate_note, reboot=True),
        Fix("dgpu-power-save", "Let the NVIDIA GPU power down when idle (Surface Book)",
            "Writes the settings the Surface Hotplug wiki gives for runtime power management of the discrete GPU: a "
            "udev rule that sets it to auto and the NVIDIA driver options for automatic D3cold. Without them the GPU "
            "can idle at 10 W or more and warm the device. Takes effect after a restart.",
            "Graphics", dgpu.HOTPLUG_WIKI, "optional",
            applies=lambda c: surface(c) and dgpu.pm_applies(c),
            detect=dgpu.pm_detect, apply=dgpu.pm_apply, revert=dgpu.pm_revert, note=dgpu.pm_note, reboot=True),
        Fix("nvidia-persistenced-off", "Stop nvidia-persistenced from keeping the GPU awake (Surface Book)",
            "The wiki says the NVIDIA persistence daemon prevents the GPU from entering D3cold. This turns it off.",
            "Graphics", dgpu.HOTPLUG_WIKI, "optional",
            applies=lambda c: surface(c) and dgpu.persistenced_applies(c),
            detect=dgpu.persistenced_detect, apply=dgpu.persistenced_apply, revert=dgpu.persistenced_revert),
        Fix("nvidia-sleep-hooks", "Let the NVIDIA driver sleep and wake with the device (Surface Book)",
            "The wiki asks for NVIDIA's suspend, hibernate and resume services to be enabled, so the device can sleep "
            "even while the NVIDIA driver is loaded.",
            "Graphics", dgpu.HOTPLUG_WIKI, "optional",
            applies=lambda c: surface(c) and dgpu.sleep_hooks_applies(c),
            detect=dgpu.sleep_hooks_detect, apply=dgpu.sleep_hooks_apply, revert=dgpu.sleep_hooks_revert),
        Fix("detach-gpu-guard", "Keep the NVIDIA GPU safe when the screen is detached (Surface Book)",
            "Takes the NVIDIA GPU off the bus before the screen unlocks and brings it back when the screen returns, so "
            "that pulling the screen cannot leave the GPU missing until a restart. The screen stays locked, with a "
            "notification saying why, while a program has the GPU open or if the driver will not let go. Covers the "
            "hardware button and this app's Detach button, and keeps the stock handler's USB unmounting. "
            "Not yet tried on a Surface Book.",
            "Surface Book", "https://github.com/linux-surface/surface-dtx-daemon", "optional",
            applies=lambda c: surface(c) and dgpu.guard_applies(c),
            detect=dgpu.guard_detect, apply=dgpu.guard_apply, revert=dgpu.guard_revert, note=dgpu.guard_note),
        Fix("iptsd-palm-rejection", "Ignore touch while the pen or a palm is on the screen",
            "Sets iptsd's DisableOnStylus and DisableOnPalm for the touchscreen: the screen stops reacting to your "
            "hand while the pen is near it or a palm rests on it, so you can write without stray touches. Written "
            "as a drop-in file in /etc/iptsd.d and iptsd is restarted.",
            "Touch", "https://github.com/linux-surface/iptsd", "optional",
            applies=lambda c: surface(c) and sysfs.have("iptsd") and general.has_touchscreen(),
            detect=_PALM[0], apply=_PALM[1], revert=_PALM[2]),
        Fix("dualboot-clock", "Clock is wrong after starting Windows",
            "Windows keeps the hardware clock in local time and Linux in UTC, so the time jumps when you switch. "
            "This makes Linux use local time too. Only shown when Windows is installed.",
            "Boot", general.WIKI_SETUP, "optional",
            applies=lambda c: surface(c) and general.windows_installed() and sysfs.have("timedatectl"),
            detect=general.rtc_detect, apply=general.rtc_apply, revert=general.rtc_revert),
        Fix("firefox-x11-touch", "Firefox touch scrolling on X11",
            "In an X11 session Firefox treats touch as a mouse, so dragging selects text instead of scrolling. "
            "Adds MOZ_USE_XINPUT2=1 to /etc/environment. Wayland sessions don't need it. Log out and back in "
            "after applying.",
            "Input", general.WIKI_SETUP, "optional",
            applies=lambda c: surface(c) and general.firefox_installed() and general.has_touchscreen(),
            detect=general.xinput2_detect, apply=general.xinput2_apply, revert=general.xinput2_revert),
        Fix("ipu3-firmware", "Camera firmware missing (IPU3)",
            "Installs ipu3-fw.bin, which the Intel camera processor needs to load at boot.",
            "Camera", WIKI + "Camera-Support", "recommended",
            applies=lambda c: surface(c) and _ipu3(c),
            detect=lambda c: "applied" if _ipu3_have(c) else "available",
            apply=_ipu3_apply, reboot=True),
        # --- advisories: real issues the wiki documents but that cannot be fixed safely from software
        Fix("s5-shutdown", "Shutdown does not power off (12th gen Intel)",
            "On this generation a normal shutdown can leave the device on. The workaround boots a tiny EFI "
            "shell to power off, and needs Secure Boot off or a signed shell.",
            "Boot", WIKI + "Intel-12th-Generation-Devices-Issues", "advisory",
            applies=lambda c: c.dev.model_in(INTEL_12TH), detect=lambda c: "available",
            steps="Follow the 'Power state/operation workaround via EFI Shell' section of the wiki page."),
        Fix("tlp-warning", "TLP can slow Surface devices",
            "TLP is installed and running. The linux-surface project warns that it can cause slowdowns and "
            "hangs unless configured carefully. The performance profile control here may be overridden by it.",
            "Thermals", "https://github.com/linux-surface/linux-surface#notes", "advisory",
            applies=lambda c: surface(c) and sysfs.have("tlp") and sysfs.run(["systemctl", "is-active", "tlp"]).stdout.strip() == "active",
            detect=lambda c: "available",
            steps="Disable TLP (sudo systemctl disable --now tlp) and use power-profiles-daemon, or review its config."),
        Fix("marvell-wifi-bluetooth", "Wi-Fi unreliable with Bluetooth on (2.4 GHz)",
            "The Marvell Wi-Fi and Bluetooth card drops out when Bluetooth is on and Wi-Fi is connected on the 2.4 GHz "
            "band. Shown only while both are true right now.",
            "Wi-Fi", WIKI + "Surface-Book-2", "advisory",
            applies=lambda c: c.dev.model_in(MARVELL_MODELS) and wireless.on_2ghz_with_bluetooth(),
            detect=lambda c: "available",
            steps="Turn Bluetooth off when you don't need it, or connect to the 5 GHz band of your network."),
        Fix("marvell-ble-paired", "Paired Bluetooth Low Energy devices block power saving",
            "The Marvell Wi-Fi and Bluetooth chip has a firmware bug: while any Bluetooth Low Energy device is paired "
            "(paired, not connected), the whole system is stopped from saving power. Shown only when such devices are "
            "paired.",
            "Wi-Fi", WIKI + "Supported-Devices-and-Features", "advisory",
            applies=lambda c: c.dev.model_in(MARVELL_MODELS) and bool(bluetooth.paired_le_devices()),
            detect=lambda c: "available",
            note=lambda c: "Paired Bluetooth Low Energy devices: " + ", ".join(
                d["name"] for d in (bluetooth.paired_le_devices() or [])) + ".",
            steps="For the best battery life, unpair Bluetooth Low Energy devices you don't need, including the Surface "
                  "Pen (in your Bluetooth settings, or with bluetoothctl remove <address>)."),
        Fix("marvell-wpa3", "Wi-Fi networks using WPA3 won't work well (Marvell card)",
            "The Marvell Wi-Fi card does not support WPA3. Shown only when you have saved networks that use it.",
            "Wi-Fi", WIKI + "Surface-Book-2", "advisory",
            applies=lambda c: c.dev.model_in(MARVELL_MODELS) and bool(wireless.sae_connections()),
            detect=lambda c: "available",
            note=lambda c: "Saved networks using WPA3: " + ", ".join(wireless.sae_connections()) + ".",
            steps="Switch those networks to WPA2 on your router, or turn on its WPA2/WPA3 transition mode so this card "
                  "can connect with WPA2."),
        Fix("book2-fedora-atomic", "Fedora Atomic hangs at boot (Surface Book 2)",
            "Every Fedora Atomic variant (Silverblue, Kinoite, Bazzite, ...) hangs at the \"Switch Root\" stage on the "
            "Surface Book 2, according to the linux-surface wiki.",
            "Boot", WIKI + "Surface-Book-2", "advisory",
            applies=lambda c: c.dev.model_in(("Surface Book 2",)) and c.distro.family == "fedora" and c.distro.immutable,
            detect=lambda c: "available",
            steps="This is tracked in Bazzite issue 3456 (https://github.com/ublue-os/bazzite/issues/3456). Until it is "
                  "fixed, use a regular Fedora Workstation install on this model."),
        Fix("marvell-firmware-arch", "Wi-Fi card not recognised (Arch: linux-firmware-marvell)",
            "On Arch the Marvell Wi-Fi card needs the linux-firmware-marvell package, which is not always installed "
            "with the base firmware.",
            "Wi-Fi", WIKI + "Surface-Book-2", "recommended",
            applies=lambda c: c.dev.model_in(MARVELL_MODELS) and c.distro.family == "arch" and sysfs.have("pacman"),
            detect=_marvell_fw_detect, apply=_marvell_fw_apply, reboot=True),
        Fix("book2-s2idle-only", "Suspend drains the battery (Surface Book 2)",
            "This firmware only offers s2idle sleep, not deep sleep, and the battery drains faster than on Windows. There "
            "is no confirmed fix. Shown only while s2idle is the only sleep mode.",
            "Power", "https://github.com/linux-surface/linux-surface/issues/1562", "advisory",
            applies=lambda c: c.dev.model_in(("Surface Book 2",)) and _sleep.state()["mem_sleep"]["modes"] == ["s2idle"],
            detect=lambda c: "available",
            steps="For long idle periods, hibernate instead (Power & Sleep, Hibernate now). It needs a swap partition or "
                  "file at least as large as your RAM and a resume= kernel argument; follow your distribution's "
                  "hibernation guide. One user in the linked issue reports losing under 1% overnight that way. The "
                  "noapic kernel argument was tried there and leaves only one CPU core, so it is not recommended."),
        Fix("book-detach-gpu", "Detaching while the NVIDIA GPU is busy (Surface Book 2 and 3)",
            "If a program has the discrete GPU open when the screen comes off, the GPU stays missing until you restart "
            "and the touchscreen can stop working. Reported from hands-on testing; not in the wiki.",
            "Graphics", WIKI + "Surface-Book-2", "advisory",
            applies=lambda c: c.dev.model_in(("Surface Book 2", "Surface Book 3")), detect=lambda c: "available",
            steps="Before detaching, close anything that has the discrete GPU open. The Detach button in this app lists "
                  "them all, including programs that are not drawing with it (nvidia-smi leaves those out). The wiki's "
                  "guide to using the discrete GPU is the Surface Hotplug page: "
                  "https://github.com/linux-surface/surface-hotplug/wiki"),
        Fix("book3-nvidia", "nvidia-smi cannot talk to the GPU (Surface Book 3)",
            "Usually Secure Boot refusing the unsigned NVIDIA module.",
            "Graphics", WIKI + "Surface-Book-3", "advisory",
            applies=lambda c: c.dev.model_in(("Surface Book 3",)), detect=lambda c: "available",
            steps="Turn Secure Boot off, or sign the NVIDIA module and enrol your key, then reinstall the driver."),
        *pl4.fixes(),
        *models.fixes(),
        *community.fixes(),
        *models.advisories(),
    ]
