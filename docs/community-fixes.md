# Community fixes: what was looked at

The fixes in `src/surface_companion/fixes/community.py` come from the linux-surface issue tracker
(`linux-surface/linux-surface`, 1,784 issues and pull-request-less reports read on 2026-12-21). The wiki's own
workarounds were already in the app. This list is what the tracker added that is not in the kernel and that a person
can apply and undo from userspace.

## Added

| Fix | Issue | Models |
|---|---|---|
| Type Cover dead after boot or sleep: `usbcore.quirks=<id>:g` | [1059](https://github.com/linux-surface/linux-surface/issues/1059), 305, 2382 | Go 2, Go 3 |
| Charger plug/unplug noticed late: udev rule and script | [2287](https://github.com/linux-surface/linux-surface/issues/2287) | Go 3 |
| Tilt and light sensors time out: udev rule setting hysteresis to 0 | [2160](https://github.com/linux-surface/linux-surface/issues/2160) | Pro 9, Laptop Studio |
| Microphone key (F1) does nothing: hwdb entry mapping it to F20 | [2277](https://github.com/linux-surface/linux-surface/issues/2277) | keyboards 045e:09ae |
| Bluetooth won't start (SAP plugin): systemd drop-in | [568](https://github.com/linux-surface/linux-surface/issues/568) | any, only when the log shows it |
| Boot crash: `module_blacklist=ucsi_surface_hid` | [2463](https://github.com/linux-surface/linux-surface/issues/2463) | Pro 10 |
| 200 MHz throttling: `processor.ignore_ppc=1` | [1917](https://github.com/linux-surface/linux-surface/issues/1917) | Laptop 3 |

Already in the app from the wiki or earlier work, so not repeated: panel self-refresh off (`i915.enable_psr`), the
lid-wake and GPE interrupt fixes, the Book 2 power-limit module, the Marvell Wi-Fi fixes, Firefox touch on X11.

## Looked at and left out

- Reports with no workaround, or where the fix is a kernel patch (battery status, cameras, IPTS/ITHC touch drivers,
  most Surface Aggregator issues).
- Workarounds that need hardware nobody here has to check: `uhubctl` power-cycling for the Surface Studio (2236),
  HID-BPF programs for Go 3 touchpads (2382), a source patch for the Laptop 5 light sensor (1584), the LUKS/TPM2
  route on the Pro 8 (2039; it changes disk encryption, so it is advice, not a button).
- Fixes that change the user's data or security setup rather than the Surface (MOK enrolment recipes, GRUB hangs).
- Anything the kernel or the wiki has since fixed.

The tracker is large and keeps growing; this is a first pass over the issues that had a worked-out fix with code in
them. More can be added the same way.
