# Hardware test checklist

Automated tests run against a fake system. These steps are what only a real machine can show. None of them needs a
terminal password; the commands only read.

Write down the model, Ubuntu release and app version first. If a step fails, attach
`/var/log/surface-companion/actions.log` and the report from the app's System test page.

## Both machines: fresh Kubuntu 26.04 from the install drive

1. Write the drive from the app (Software & Updates, Advanced view) and install Kubuntu from it.
2. At first login the "Set up Surface" popup appears. Choose Yes, pick the Secure Boot option, type your password once.
3. Restart. With Secure Boot kept: the blue screen asks to enrol the key (code `surface`).
4. Surface Companion's first-run setup opens by itself. Answer the questions page, check the Customize list matches your answers, tick two items that conflict (keyboard wake and "prevent battery wakeups") and confirm the first is unticked. Choose "Preview without changing anything": nothing changes.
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

CPU current limit (opt-in; makes the CPU hotter)
- [ ] Before: run a load (`stress-ng --cpu 8` or a game) and note the clock in `grep MHz /proc/cpuinfo`. Expect 1.4-1.7 GHz.
- [ ] Secure Boot off: tick "CPU stuck below 2 GHz under load" in setup (or apply it on the Fixes page). `sudo rdmsr -p 0 0x601`
      ends in `18` (`0x118`, 35 W). Under the same load the clock is above 3 GHz and the temperature settles.
- [ ] Suspend and wake: the value still ends in `18` afterwards (`systemctl status surface-pl4.service` shows it ran).
- [ ] Undo: the value goes back to what it was before (`0x78`), and the service and files are gone.
- [ ] Secure Boot on, key enrolled: apply "…with Secure Boot on". `lsmod | grep surface_pl4` lists it, `dmesg | grep surface_pl4`
      says the limit was set, and the clock rises. After suspend and after a kernel update it still works.
- [ ] Secure Boot on, no key enrolled: applying stops with a message about enrolling a key; nothing is written.

Raising the power limits (opt-in)
- [ ] Power & heat shows the firmware's PL1 and PL2 under "In effect now". Write them down.
- [ ] Choose "Max performance" and confirm: "In effect now" shows 28 W and 40 W, and the same under
      `cat /sys/class/powercap/intel-rapl:0/constraint_{0,1}_power_limit_uw`.
- [ ] Run a one-thread load, then an all-core load, and compare "Held back by" and the clock with Default.
- [ ] Choose Default: the firmware's numbers come back. If a limit can't be changed, an error names the file.

Disconnect warning (only if the base really drops)
- [ ] The notification "GPU disconnected, save your work and reboot." appears.
      `journalctl -u surface-companion-watch` shows it watching a PCIe port.

Tuning page (Advanced view)
- [ ] Clock, temperature, power and "Held back by" move while a game runs.
- [ ] If the offset control is there: +15 MHz, play, then Reset. If it is not there, the driver doesn't allow it.

Steam in gamescope (either machine, with Steam installed from the .deb)
- [ ] Cores & graphics → "Steam with upscaling": install gamescope if asked, switch it on. The status line shows the
      screen's size and the game size.
- [ ] With Steam closed, switch it on. Close Steam if it was open, start it from the menu: it is a normal window.
      Installed games show `surface-companion-game %command%` under Properties → Launch options.
- [ ] Press Play: the game opens in a fullscreen gamescope window; `ps` shows `gamescope ... -- <game>`, and on the
      Book 2 the game runs on the NVIDIA GPU (`nvidia-smi`). Clear the option on one game: it starts normally.
- [ ] Start a game at Quality (67%): MangoHud or the game's own counter shows the lower size, the picture is sharp,
      and the frame rate is better than at Native. Super+U switches FSR off and on.
- [ ] Click a steam:// link while Steam runs: it reaches the running Steam and no second gamescope opens.
- [ ] Switch it off: Steam starts normally again from the menu.

## Final test

Fresh Kubuntu from the drive, run setup once, then play for an hour with no manual steps.

- [ ] No freeze, no driver hang, no password prompts, no error notifications.

## Kernel card (Software & Updates)

- [ ] The card lists the installed kernels, newest first, with "running now" on the current one.
- [ ] "Start this one" on an older Surface kernel asks for the password, then after a restart `uname -r` shows it. A
      newer kernel installed later does not become the one that starts.
- [ ] "Go back to starting the newest kernel" removes the choice; after a restart the newest runs again.
- [ ] "Delete N old kernels" lists them, keeps the running one, the chosen one and the two newest of each kind, and
      `ls /boot/vmlinuz-*` shows the rest gone. The system still starts.
- [ ] Gamescope game resolution: Low, Ultra performance and Minimum start a game at a small picture without a crash.

## Wild OS (Debian 13, KDE, Kicksecure hardening)

Not yet tried on real hardware. Install the `.deb` and check:

- [ ] The app opens, and Home shows the model and "Wild OS" as the distribution, with no "not recognised" warning on
      Software & Updates.
- [ ] "Install everything recommended" adds the linux-surface repository and the kernel; the new kernel starts
      (Secure Boot: enrol the key when asked).
- [ ] Hardening doesn't get in the way: CPU power limits can be set (needs `msr` access), the performance profile
      switches, fixes apply, and the background service stays running. Note anything AppArmor or the USB-device
      approval blocks (`journalctl -t kernel | grep -i apparmor`).
- [ ] Wild OS's own update server and this app's Surface-only updates don't fight each other.

