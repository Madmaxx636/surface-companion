# Hardware test checklist

Automated tests run against a fake system. These steps are what only a real machine can show. None of them needs a
terminal password; the commands only read.

Write down the model, Ubuntu release and app version first. If a step fails, attach
`/var/log/surface-companion/actions.log` and the report from the app's System test page.

## Both machines: fresh Kubuntu 26.04 from the install drive

1. Write the drive from the app (Software & Updates, Advanced view) and install Kubuntu from it.
2. At first login the "Set up Surface" popup appears. Choose Yes, pick the Secure Boot option, type your password once.
3. Restart. With Secure Boot kept: the blue screen asks to enrol the key (code `surface`).
4. Surface Companion's first-run setup opens by itself. Choose "Preview without changing anything": nothing changes.
5. Run setup and choose **Apply all**. No step should ask for a password again.
6. Restart, then check:
   - [ ] `uname -r` ends in `surface`, without picking it in the boot menu.
   - [ ] Touch and pen work.
   - [ ] Unplug the charger: `powerprofilesctl get` says `balanced`. Plug in: `performance`.
   - [ ] Fixes page: nothing shows **Failed**; recommended fixes show **Applied**.
   - [ ] Suspend and wake three times. No error notifications, and
         `journalctl -b -u surface-companion` has no repeated "not restored" lines.
   - [ ] Run setup again: every step says it is already in place or is not offered.

## Surface Laptop 3

- [ ] Sleep on battery overnight: it stays asleep, and plugging the charger in does not wake it.
- [ ] Performance page lists performance modes. If it says they are switched off, apply "Performance modes are
      switched off" on the Fixes page and check they appear.
- [ ] "CPU throttles hard when hot" is not offered (or, if it was applied before, undo it).

## Surface Book 2 (GTX 1050)

Drivers
- [ ] `lsmod | grep -E "surface_(aggregator|dtx|hotplug)"` lists all three.
- [ ] `nvidia-smi` shows the GTX 1050 and driver 580.
- [ ] If it says "No devices were found", the Fixes page shows which driver has the GPU. Send that line.
- [ ] "Let the NVIDIA GPU power down when idle" is **not** offered.

Games
- [ ] Start Steam from the menu, then a game with no launch options. `nvidia-smi` lists the game.
- [ ] Steam no longer starts by itself at login.

Detach
- [ ] Press the detach button with nothing using the GPU: the screen releases, reattaches, and **no** "GPU
      disconnected" warning appears.

Disconnect warning (only if the base really drops)
- [ ] The notification "GPU disconnected, save your work and reboot." appears.
      `journalctl -u surface-companion-watch` shows it watching a PCIe port.

Tuning page (Advanced view)
- [ ] Clock, temperature, power and "Held back by" move while a game runs.
- [ ] If the offset control is there: +15 MHz, play, then Reset. If it is not there, the driver doesn't allow it.

## Final test

Fresh Kubuntu from the drive, run setup once, then play for an hour with no manual steps.

- [ ] No freeze, no driver hang, no password prompts, no error notifications.
