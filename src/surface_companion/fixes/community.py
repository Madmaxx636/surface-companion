"""Workarounds from the linux-surface issue tracker that are not in the kernel or on the wiki.

Each one was posted in an issue by someone who tried it, so they are all optional, say so, and link the issue they come
from. They change one small thing and can be undone. See `docs/community-fixes.md` for what was looked at and left out.
"""
from __future__ import annotations

import re

from .. import sysfs
from . import bootloader
from .base import Ctx, Fix, Log, is_managed, remove_managed, sh, write_managed
from .models import UNTESTED_ISSUE, arg_fix, file_fix

ISSUES = "https://github.com/linux-surface/linux-surface/issues/"


def _usb_ids() -> list[tuple[str, str, str]]:
    """(vendor, product, name) of every Microsoft USB device that is a keyboard cover or a keyboard."""
    out = []
    for d in sysfs.glob("/sys/bus/usb/devices/*"):
        if sysfs.read(d / "idVendor") == "045e":
            out.append(("045e", sysfs.read(d / "idProduct", "") or "", sysfs.read(d / "product", "") or ""))
    return out


def cover_id(c: Ctx) -> str:
    """The Type Cover's USB id on a Surface Go, read from the bus; the Go 3's 045e:09b5 when it can't be read."""
    for v, p, name in _usb_ids():
        if p and re.search(r"type cover|keyboard", name, re.I):
            return f"{v}:{p}"
    return "045e:09b5" if c.dev.model_in(("Surface Go 3",)) else ""


def _input_devices() -> str:
    return sysfs.read("/proc/bus/input/devices", "") or ""


def fixes() -> list[Fix]:
    from . import models
    can_boot = bootloader.can_manage

    # ---- Surface Go 2 and 3: the Type Cover's USB initialisation (issue 1059, 305, 2382)
    def cover_arg(c: Ctx) -> str:
        return f"usbcore.quirks={cover_id(c)}:g"

    def cover_detect(c: Ctx) -> str:
        a = cover_arg(c)
        return "applied" if bootloader.in_use(a) or bootloader.in_config(a) else "available"

    # ---- Surface Go 3: charger plug and unplug (issue 2287)
    ac_rule = "/etc/udev/rules.d/99-surface-go3-ac-notify.rules"
    ac_script = "/usr/local/sbin/surface-go3-ac-notify"
    rule_body = ('ACTION=="change", SUBSYSTEM=="power_supply", KERNEL=="BAT1", ENV{SYNTH_UUID}!="?*", '
                 f'RUN+="{ac_script}"\n')
    script_body = """#!/bin/sh
# The Surface Go 3 firmware only notifies the battery when the charger is plugged in or pulled out, never the charger,
# so the desktop notices at its next poll (30 s to 2 min). Tell the charger it changed, then refresh the battery once
# more after the embedded controller has updated it. From linux-surface issue 2287.
echo change > /sys/class/power_supply/ACAD/uevent
systemd-run --no-block --quiet --collect --on-active=3 \\
    /bin/sh -c 'echo "change 5ac0a3e2-6c7f-4b53-9a61-2287c0de2287" > /sys/class/power_supply/BAT1/uevent'
"""

    def ac_detect(c: Ctx) -> str:
        return "applied" if is_managed(ac_rule) and is_managed(ac_script) else "available"

    def ac_apply(c: Ctx, log: Log) -> None:
        write_managed(ac_script, script_body, 0o755)
        write_managed(ac_rule, rule_body)
        sh(["udevadm", "control", "--reload"], log)

    def ac_revert(c: Ctx, log: Log) -> None:
        remove_managed(ac_rule)
        remove_managed(ac_script)
        sh(["udevadm", "control", "--reload"], log)

    # ---- Surface Pro 9, Laptop Studio: sensors that only report on change (issue 2160)
    models_rule = ("Surface Pro 9", "Surface Laptop Studio")
    sensors_path = "/etc/udev/rules.d/81-surface-companion-sensors.rules"
    sensors_body = (
        'ACTION=="remove", GOTO="sc_sensors_end"\n'
        'SUBSYSTEM!="iio", GOTO="sc_sensors_end"\n'
        'KERNEL!="iio:device*", GOTO="sc_sensors_end"\n'
        + "".join(f'ATTR{{[dmi/id]product_name}}=="{m}", GOTO="sc_sensors_model"\n' for m in models_rule) +
        'GOTO="sc_sensors_end"\n'
        'LABEL="sc_sensors_model"\n'
        'KERNELS!="0019:045E:*", GOTO="sc_sensors_end"\n'
        'KERNELS=="HID-SENSOR-200073.*", ATTR{in_accel_hysteresis}="0"\n'
        'KERNELS=="HID-SENSOR-200041.*", ATTR{in_illuminance_hysteresis}="0", '
        'ATTR{in_illuminance_hysteresis_relative}="0"\n'
        'KERNELS=="HID-SENSOR-200041.*", ATTR{in_intensity_hysteresis}="0", '
        'ATTR{in_intensity_hysteresis_relative}="0"\n'
        'KERNELS=="HID-SENSOR-200041.*", ATTR{in_chromaticity_hysteresis}="0", '
        'ATTR{in_chromaticity_hysteresis_relative}="0"\n'
        'LABEL="sc_sensors_end"\n')

    def reload_sensors(c: Ctx, log: Log) -> None:
        sh(["udevadm", "control", "--reload"], log)
        sysfs.run(["udevadm", "trigger", "--settle", "--action=change", "--subsystem-match=iio"], timeout=30)
        if sysfs.have("systemctl"):
            sysfs.run(["systemctl", "restart", "iio-sensor-proxy"], timeout=30)
    sensors = file_fix(sensors_path, sensors_body, after_apply=reload_sensors, after_revert=reload_sensors)

    # ---- the microphone key (issue 2277): keyboards 045e:09ae send it as BTN_0, which the keyboard driver drops
    mic_path = "/etc/udev/hwdb.d/61-surface-companion-micmute.hwdb"
    mic_body = "evdev:input:b0019v045Ep09AE*\n KEYBOARD_KEY_000100e1=f20\n"

    def mic_reload(c: Ctx, log: Log) -> None:
        sh(["systemd-hwdb", "update"], log)
        sh(["udevadm", "control", "--reload"], log)
        sysfs.run(["udevadm", "trigger", "--action=change", "--subsystem-match=input"], timeout=30)
    mic = file_fix(mic_path, mic_body, after_apply=mic_reload, after_revert=mic_reload)

    # ---- Bluetooth that won't start because of the SAP plugin (issue 568)
    bt_path = "/etc/systemd/system/bluetooth.service.d/50-surface-companion-nosap.conf"

    def bluetoothd() -> str:
        return next((p for p in ("/usr/lib/bluetooth/bluetoothd", "/usr/libexec/bluetooth/bluetoothd")
                     if sysfs.p(p).exists()), "")

    def sap_failing() -> bool:
        if not bluetoothd():
            return False
        log = sysfs.run(["journalctl", "-u", "bluetooth", "-b", "--no-pager", "-n", "400", "-o", "cat"], timeout=20).stdout
        return bool(re.search(r"sap.*(fail|error|unable)|(fail|error|unable).*sap", log or "", re.I))

    def bt_body_apply(c: Ctx, log: Log) -> None:
        write_managed(bt_path, f"[Service]\nExecStart=\nExecStart={bluetoothd()} --noplugin=sap\n")
        sh(["systemctl", "daemon-reload"], log)
        sysfs.run(["systemctl", "restart", "bluetooth"], timeout=30)

    def bt_revert(c: Ctx, log: Log) -> None:
        remove_managed(bt_path)
        sh(["systemctl", "daemon-reload"], log)
        sysfs.run(["systemctl", "restart", "bluetooth"], timeout=30)

    ucsi = arg_fix("module_blacklist=ucsi_surface_hid")
    ppc = arg_fix("processor.ignore_ppc=1")
    SRC = UNTESTED_ISSUE

    return [
        Fix("go-usb-cover-quirk", "Type Cover touchpad or keyboard dead after boot or sleep (Surface Go 2, Go 3)",
            "Adds usbcore.quirks=<the Type Cover's id>:g to the kernel command line, which makes the USB driver wait "
            "while it starts the cover. Reported to bring back a touchpad that stays dead until the cover is re-attached." + SRC,
            "Input", ISSUES + "1059", "optional",
            applies=lambda c: c.dev.model_in(("Surface Go 2", "Surface Go 3")) and can_boot() and bool(cover_id(c)),
            detect=cover_detect, apply=lambda c, log: bootloader.add(cover_arg(c), log),
            revert=lambda c, log: bootloader.remove(cover_arg(c), log), reboot=True),
        Fix("go3-ac-notify", "Charger plug and unplug is noticed late (Surface Go 3)",
            "The firmware tells Linux the battery changed but not the charger, so the desktop only notices at its next "
            "check, 30 seconds to 2 minutes later. Adds a udev rule and a small script that pass the change on at once." + SRC,
            "Power", ISSUES + "2287", "optional",
            applies=lambda c: c.dev.model_in(("Surface Go 3",)) and sysfs.p("/sys/class/power_supply/ACAD").exists(),
            detect=ac_detect, apply=ac_apply, revert=ac_revert),
        Fix("sensors-on-change", "Screen rotation or brightness sensors time out (Surface Pro 9, Laptop Studio)",
            "The firmware makes the tilt and light sensors report only when a reading changes, but Linux can't ask for "
            "one, so iio-sensor-proxy waits 5 seconds per read and its service hangs. A udev rule sets those thresholds "
            "to 0." + SRC,
            "Input", ISSUES + "2160", "optional",
            applies=lambda c: c.dev.model_in(models_rule) and bool(sysfs.glob("/sys/bus/iio/devices/iio:device*")),
            detect=sensors[0], apply=sensors[1], revert=sensors[2]),
        Fix("micmute-key", "The microphone key (F1) does nothing",
            "Keyboards 045e:09ae send the microphone key in a way the Surface keyboard driver drops. This maps it to "
            "F20, which desktops treat as the microphone-mute key. Fn+F1 still sends F1." + SRC,
            "Input", ISSUES + "2277", "optional",
            applies=lambda c: c.dev.is_surface and re.search(r"Vendor=045e Product=09ae", _input_devices(), re.I) is not None,
            detect=mic[0], apply=mic[1], revert=mic[2]),
        Fix("bluetooth-no-sap", "Bluetooth won't turn on and its log mentions the SAP plugin",
            "Starts bluetoothd without its SAP plugin, whose failure stops the service on some Surfaces. Only offered "
            "when the Bluetooth log shows that failure." + SRC,
            "Wi-Fi", ISSUES + "568", "optional",
            applies=lambda c: c.dev.is_surface and sap_failing() or is_managed(bt_path),
            detect=lambda c: "applied" if is_managed(bt_path) else "available",
            apply=bt_body_apply, revert=bt_revert),
        Fix("sp10-ucsi-hid", "Boot crash after a kernel update (Surface Pro 10)",
            "Adds module_blacklist=ucsi_surface_hid, the workaround the maintainers gave for the Surface Pro 10 crashing at "
            "boot with this module. USB-C power negotiation through it is off while this is set." + SRC,
            "Boot", ISSUES + "2463", "optional",
            applies=lambda c: c.dev.model_in(("Surface Pro 10",)) and can_boot(),
            detect=ucsi[0], apply=ucsi[1], revert=ucsi[2], reboot=True),
        Fix("sl3-ignore-ppc", "Surface Laptop 3 drops to 200 MHz and the fans run flat out",
            "Adds processor.ignore_ppc=1, so the firmware's performance limit tables, which ask the CPU to throttle "
            "hard, are ignored. The report pairs it with lower power limits, which this app's Cores & graphics page "
            "sets." + SRC,
            "Thermals", ISSUES + "1917", "optional",
            applies=lambda c: c.dev.model_in(("Surface Laptop 3",)) and can_boot(),
            detect=ppc[0], apply=ppc[1], revert=ppc[2], reboot=True),
    ]
