# Changelog

## Unreleased

- **Surface Book: the NVIDIA GPU is disconnected before the screen unlocks, so it should come back when you reattach.**
  NVIDIA's driver waits forever if the screen comes off while a program has the GPU open, and the GPU then stays
  missing until a restart. The detach button, on the base or in the app, now takes the GPU off in software first and
  brings it back when the screen is on again or the detach is cancelled. If the driver won't let go, the screen stays
  locked and tells you. If it gets stuck anyway, the Surface Book page lists the programs in the way and can close them
  instead of restarting. This switches itself on with the detach protection below. Not yet tried on a Surface Book.
- **Memory page** (Performance, Memory). It shows what's using your memory, and when less than a quarter is free it
  compresses part of the memory of apps that have sat idle for two minutes. Nothing is closed. On computers with 8 GB
  or less this is switched on by itself.
- **A full computer no longer has to freeze.** A new fix installs earlyoom, which closes the biggest program just
  before that happens. With 8 GB or less it's applied by itself where nothing does this already.
- **Watt limits for tablet mode,** next to the plugged in and battery ones (now under "Watt and temperature limits"),
  on computers that can tell they are being used as a tablet.
- **Secure Boot: the 2 GHz fix and the virtual camera now enrol the key your drivers are really signed with.** Ubuntu
  signs them with its own key, not the one the app had been making, so the driver was refused with "Key was rejected
  by service". Apply the fix again: it asks you to approve the right key on the blue screen.
- **Surface Book: the screen stays locked while a program has the NVIDIA GPU open,** drawing with it or not, because
  pulling the screen then leaves the GPU missing until a restart. The protection for the hardware button is now
  recommended on every Surface Book, so it is switched on by itself, and it says which program is in the way. "Detach
  anyway" says what it costs and still works. Betas 0.20.1~beta.2 to 0.21.0~beta.2 let a program that only had the GPU
  open through: don't detach with those.
- **A keyboard or touchpad that KDE has switched off is spotted.** KDE can be told to ignore the Surface's own
  keyboard, which then looks broken although it works in the boot menu and on a live USB. The app now says so in a
  notification, on the Home page and in the health check, each with a button that turns it back on. A report saved
  from the app or with `surface-companion-ctl diag` also lists which input devices KDE has switched off.
- **New first start.** The app checks your model and system, shows what it will set up on one screen (what your model
  needs is already ticked), installs it with a line per step, and then tests your Surface and says what works and what
  doesn't. If a restart is needed, including for the Secure Boot key, it tells you what the blue screen will ask,
  carries on by itself after the restart and runs the tests then. Closing it early no longer counts as done: it asks
  again after the next start-up, three times at most. Enter moves on rather than skipping, and the window fits a small
  screen.
- **Windows-parity checklist and "Check it with me".** A list of what a Surface does under Windows (sleep and wake,
  touchpad, detach and re-attach, cameras, sound, updates, and more), scored per model from the health checks and your
  answers. "Check it with me" goes through the things only you can judge, one at a time, with a way to try each.
- **Sleep test.** Puts the computer to sleep, wakes it with the clock after 30 seconds and reports how it went:
  woke by itself, needed a key, logged errors, or never woke (noticed at the next start-up, with that start-up's
  log). The health check and the report show the last result.
- **Full diagnostic report.** "Full diagnostic report…" on the System test page (or `surface-companion-ctl diag`, or
  `pkexec surface-companiond --diag FILE`) runs every check and writes one text file with the score, every fix's
  state, the sleep log of the previous start-up, the graphics cards, hardware errors, the last update run, what the
  app changed recently and the last NVIDIA recovery that failed. Home folders, user names, MAC addresses, disk and
  graphics-card IDs and serial numbers are removed.
- **Touchpad click test.** For clicks you can hear but that do nothing: press the pad and see what it sent next to
  what arrived, with where on the pad and how many fingers. It tells apart a press the touchpad missed, one lost in
  software, and one that arrived as a right click. It is under Screen & Input, Touch & Pen, on the System test page
  and in "Check it with me", and the last result goes into the diagnostic report.
- **It sits in the desktop like a built-in tool.** KDE's System Settings lists it (under System, as "Surface"),
  right-clicking its icon offers Updates, Fixes and System test, each command has a manual page
  (`man surface-companion`), Tab completes them in bash, and software centres get its description and release list.
- **Follows the accent colour you picked for your desktop,** in light and dark, and changes with it while open.
- **On KDE and GNOME the tray icon is a single colour that matches the panel** instead of a blue tile.
- **Notifications go through the desktop's notification service,** so clicking one opens the app and your
  notification settings can treat them like any app's.
- **Ctrl+Q quits, Ctrl+W closes the window and F5 refreshes,** and the window opens at the size you left it.
- **Search boxes and drop-down lists** have the same rounded look as the rest of the app.
- **Using the keyboard:** Tab now shows which control you are on, and screen readers announce switches and sliders by
  name.
- **A stopped background service has a "Start it" button,** which asks for your password in the desktop's own box,
  instead of giving you a command to type. The About page does the same when the service is older than the window.
- **Every command answers `--help`,** and `surface-companion`, `-ctl` and `companiond` also `--version`.
- **From this version on, updating leaves a background service you switched off switched off.** Before, every update
  turned them all back on.
- **`install.sh` now installs the Steam upscaling commands** (`surface-companion-steam` and `-game`); before, only the
  .deb had them.
- **"Touchpad misses touches" is no longer offered where it cannot work.** It only changes pressure settings, and some
  Surface touchpads, the Surface Laptop 3's among them, report no pressure. If you switched it on there, it did
  nothing; it stays listed so you can undo it.
- **Speaker auto-mute fix failed at start-up.** On a computer where the sound card appears late, its service gave up
  and showed as a failed unit. It now waits for the card, and existing installs are repaired.
- **Updating the app from inside the app** could stop the update half way, because installing it restarts the service
  that was running the package manager. The app's own package is now installed separately, after the others, and
  installing this version from an older one's "Update all" waits for the package manager before restarting anything.
- **A fix that is waiting for you** (a restart, the Secure Boot key) is no longer reported as failed.
- **The restart-hang fix for the Surface Laptop 3 and Book 3 (`reboot=pci`) reported that it failed** even though it
  had worked, until the next restart.
- **On Fedora, fixes that add a boot option reported failure** after adding it.
- **"Performance when plugged in" and the power modes no longer fight.** Both switched the power profile when the
  charger went in, and whichever ran last won. The power modes now take over: setup carries the fix's behaviour into
  them, and choosing a mode or profile removes the old rule. The fix then shows as "Not needed".
- **The NVIDIA installer no longer uses `sudo`.** When it has to run in a terminal (with Secure Boot on), it now asks
  for your password in the desktop's own password box.
- **Opening the app again brings up the copy that is already running,** in front of other windows, instead of starting
  a second one with its own tray icon and setup window.
- **"An update failed" now says why.** A network error's message was wrapped in `<…>`, which the notification took for
  formatting and hid, leaving only "app:".
- **A background service that stops during a change** (a crash, or a restart by a package update) no longer leaves the
  window waiting for ever.
- **A damaged settings or state file** is now ignored; before, it could stop the service or the window from starting.
  An unreadable byte in a command's output (kernel logs can have them) no longer stops a check either.
- **A user or computer name that is also a folder name** ("dev", "run") no longer rewrites system paths in the bug log.
- **Surface Book: the app no longer blocks its own detach.** Every Qt window opens the graphics device, even one that
  draws only with the CPU, and on a Surface Book that can be the NVIDIA chip, so the detach check named
  "python3" (the app itself) as using the GPU. The window now opens none, and programs it names are shown by name
  (Surface Companion, or the script) instead of "python3".
- **The update check accepts GitHub's `0.20.1.beta.1` spelling** of a beta version.
- **Virtual camera under Secure Boot.** The fix used to stop and ask you to install v4l2loopback-dkms and sign it
  yourself. It now makes a signing key the same way the Book 2 CPU-limit fix does (one restart, the blue key screen,
  password surface), then installs v4l2loopback-dkms and builds it signed.
- **Bug report for a computer that won't wake.** The saved report now has the lockdown state, the sleep modes, the
  `resume=` argument and the last sleep-related kernel lines of the previous start-up, which is where a hung wake
  leaves its reason.

## 0.20.0

- **Fixes page, sorted into sections.** Fixes are grouped by what they are about (Boot, Power, Thermals, Graphics,
  Input and so on). A section opens by itself when something in it needs attention and stays as you leave it; its
  heading says how many fixes need attention, are in place or are optional. A search box and a filter (everything,
  needs attention, in place, optional, information only) sit above the list, with a one-line count.
- **Seven new fixes from the linux-surface issue tracker**, all optional and linked to the issue they came from:
  Type Cover dead after boot or sleep (Surface Go 2 and 3), charger plug and unplug noticed late (Go 3), tilt and
  light sensors timing out (Pro 9, Laptop Studio), the microphone key doing nothing (keyboards 045e:09ae), Bluetooth
  failing on the SAP plugin (offered only when its log shows that), a boot crash (Pro 10) and 200 MHz throttling
  (Laptop 3). `docs/community-fixes.md` lists what was read and what was left out, and why.
- **Stable and Beta update channels.** About has a new "Update channel" setting. Stable (the default) only gets
  milestone releases. Beta gets every build, hotfixes first, as pre-releases and from a new `beta` section of the apt
  repository, which the app adds as a second apt source when you pick Beta and removes when you go back. "Update now",
  the update banner and `apt upgrade` all follow the channel. A beta is versioned as the next release plus `~beta.N`, so
  the stable release always replaces it. `RELEASING.md` describes how builds are cut.

## 0.19.4

Milestone release. Brings together 0.18.0 to 0.19.4; each version's changes are below, newest first.

### 0.19.4

- **Touchpad click change from 0.19.3 removed.** Switching KDE to corner right-click and tap to click did not address
  presses that are heard but ignored, and it was hard to find and turn off. The app puts your earlier touchpad
  settings back once, the next time it starts.
- **New optional fix for touchpads that miss touches.** "Touchpad misses touches, or ignores a touch while you press"
  tells libinput to accept lighter contact and to stop reading a firm press as a palm, on every Surface touchpad. It
  is untested on hardware.
- **Surface Book: the NVIDIA GPU that is on the bus but has no driver.** "nvidia-smi says: No devices found. Kernel
  driver in use: none" means the chip is there and the NVIDIA module is loaded, but nothing drives the chip (what a GPU
  that returned after the module was loaded looks like). "Look for the GPU again" (and the automatic look after the
  base is put back) now wakes the chip, asks the NVIDIA driver to take it, and if that fails takes the idle chip off
  the PCI bus and lets the bus find it again, then reports the kernel's own lines if it still won't work. The card
  also shows in this state, not only when the chip is missing, and the driver check explains it in words.

### 0.19.3

- **Fewer lost clicks.** The Home page threw away and rebuilt its banners and its "Review" buttons every 2.5 seconds, so
  a click that landed just as they were replaced did nothing and had to be repeated. They are now only rebuilt when
  what they show changes.
- **Touchpad: clicks that don't register or turn into right-clicks (KDE).** A new fix, on by default for Surface
  devices, switches each touchpad to the Windows way of clicking: the bottom-right corner is the right button and
  tapping clicks, instead of counting fingers (KDE's two-finger click counts a resting thumb or palm as an extra
  finger). It takes effect straight away, and undoing it puts back the values you had. I could only check this
  against the settings on a Surface Laptop 3; if presses are still lost afterwards, the cause is lower down.
- **Fixed a crash on Cores & graphics.** Opening the page a second time on a Surface Book raised an error while it
  cleared the app list (the list ends in blank space, which has nothing to delete).
- **"Stop nvidia-persistenced" no longer fails its own check.** Where the NVIDIA service has no start-up entry of its
  own (systemd calls that "static"), the fix was counted as still on, so it always reported "ran without an error, but
  it is not in place". It now counts as off once the service is stopped, and masks it if something else keeps
  starting it.
- **"The NVIDIA driver is installed but not working" now says why.** It names the likely cause: Secure Boot rejecting
  the unsigned NVIDIA module, a driver that was not built for the running kernel (with the DKMS state), a version
  mismatch that needs a restart, or a module that did not load, with the kernel's own message. The saved report now
  includes that text.

### 0.19.2

- **Surface Book: "Look for the GPU again" now shows up when it should.** The page treated "the keyboard base is attached
  but the clipboard battery is too low to detach it" as "no base", so with a low clipboard battery the button was hidden
  and the automatic look after re-attaching skipped itself. It now reads that state correctly, and the button shows
  whenever there is no NVIDIA GPU and the base is not known to be detached.

### 0.19.1

- **Surface Book: the GPU is looked for again after the keyboard base is put back.** When the base is re-attached and
  the NVIDIA GPU is not on the PCI bus, the background service waits for the bus to settle and asks it to look again
  (a PCI rescan), loads the NVIDIA driver if the chip is back without one, and tells you only if that did not work. The
  Surface Book page has a "NVIDIA GPU not found" card with a "Look for the GPU again" button for doing it by hand; if
  it still is not there, the result lists what the PCI bus and the kernel log show, so there is something to report.
  This is a recovery, not a diagnosis: I could not reproduce the problem on a Surface Book, so the cause is still
  unconfirmed.

### 0.19.0

- **Windows-style power modes.** A new "Power mode" card at the top of Performance & Thermals has the three choices
  Windows has (Best power efficiency, Balanced, Best performance), one for when the charger is plugged in and one for
  when it is not. A mode sets the Surface performance profile, the CPU's energy bias (how much it favours speed over
  saving power, which is what Windows changes) and the CPU's thermal and power limits preset, and it is put back when you
  plug in or unplug and after sleep. Nothing is ever raised past the firmware's own limits. Choosing a profile by hand
  or the older "Automatic" pair replaces the modes; "System" hands that source back.
- **Boost time.** The CPU limits card has a new "Boost time" slider: how long the CPU may run above its sustained power
  limit before it falls back (about 32 seconds on the machines I checked). It can always be shortened. Making it longer
  than the firmware's needs "Allow power above the firmware's" to be on, stops at 56 seconds, and the "Max performance"
  preset now uses it. Only shown on computers whose CPU exposes it; the very short burst window is never touched.
- **Boost on demand.** Best performance also turns on the CPU's boost-on-demand (intel_pstate's HWP dynamic boost), so it
  jumps to full speed when something has been waiting on the disk or a device instead of ramping up. The other modes
  leave it at the kernel's default (off). Only on kernels that have it.
- **First-run setup starts on Balanced for both**, as Windows does, unless you had already chosen a profile.

### 0.18.0

- **The stress test covers the graphics chip too, and is no longer hidden in the Advanced view.** On the System test
  page, tick the CPU, pick "Built-in Intel graphics" (or "NVIDIA graphics" on a Surface Book), choose 30, 60 or 120
  seconds and start. It watches temperature, clock speed, package power (watts), fan and throttling for the CPU, and
  clock, temperature, power and the chip's own throttle reasons for NVIDIA graphics. It stops by itself above 95 °C
  (92 °C for the graphics chip). The result says whether the CPU and the graphics chip held their speed.
- **The graphics load needs no extra software and says which chip it really ran on.** It is a heavy shader drawn off
  screen by Qt, started in your own session. If you asked for the NVIDIA chip and the system rendered on Intel
  instead, the result says so rather than reporting numbers for an idle chip.

## 0.17.2

Milestone release. Brings together 0.16.0 to 0.17.2; each version's changes are below, newest first.

### 0.17.2

- **The fixes that bring a Surface close to how it runs under Windows now apply by themselves.** After first-run
  setup, the background service applies them and puts them back after updates: the Surface Book 2 CPU limit (default
  35 W, either version, picked by Secure Boot), the NVIDIA sleep hooks, persistence daemon off
  on Surface Books, and on every model the thermald configuration, performance-mode driver fix. Each is limited to the models it applies to. Fixes nobody has tried on hardware yet (the detach guard, the
  GPE storm fix), and touch palm rejection, which changes how the screen behaves for everyone, stay opt-in. Undo one by hand and it stays undone.
- **Secure Boot key: the background run waits instead of failing.** When the CPU limit needs the key enrolled first,
  the Fixes page shows "Waiting for you" with the steps, rather than counting a failure and giving up after two.
- **Surface Book 2 keyboard wake.** The Book 2's keyboard base is on the Surface Aggregator, not USB, so
  "Keyboard doesn't wake the device" is now the Aggregator fix there. The USB version, which always said the base
  "was not found", is only offered when a built-in USB keyboard actually exists.
- **First-run setup now offers every optional fix for your model.** The Customize list used to show only a short
  list of comforts. It now includes every optional fix that applies to the computer (graphics, audio, touch, power,
  Wi-Fi and so on), grouped, with a note on those that are untested or need a restart. They start unticked.
- **The fixes a Surface Book needs start ticked.** The CPU current limit (the 1.6 GHz cap on a Surface Book 2, in
  both the Secure Boot off and on versions), the NVIDIA sleep hooks, persistence daemon off, the
  thermald configuration and the performance-mode driver fix are ticked by default where they
  apply. The "do you want the most speed" question can still turn the CPU limit off, and the app still asks before
  each hot one.
- **One failed fix no longer stops the rest of setup.** Before, a fix that needed a restart first (the Secure Boot
  key for the CPU limit) ended the run; now the remaining fixes still go ahead.

### 0.17.1

- **"Update available" banner on the About page.** The app now checks GitHub for a newer release (at most once an
  hour) whether or not automatic updates are on. When one exists, the About page shows a banner with an **Update now**
  button that downloads the release, checks it against its published checksum and installs it (Ubuntu, Kubuntu and
  Debian). On other systems the banner points to the download page. Before this, a switched-off automatic-updates
  setting meant you never heard about new versions.

### 0.17.0

- **About page.** A new About entry in the sidebar shows the app and background-service versions (and warns when
  they differ, which is what happens after an update before a restart), Python and Qt, your model, kernel, system and
  Secure Boot state, the version of each installed Surface component, every fix that applies and where it stands, and
  the kernel modules this app built. "Copy all version info" puts it on the clipboard for a bug report, with personal
  details removed. The Bug log card moved here from Software & Updates.
- **First-run setup is now a real installer.** After the scan there is a page of questions, shown only when they
  apply to your model: wake from the keyboard, wake when the lid opens, waking in a bag, hibernation, compressed memory
  (zram), dual-booting Windows, and maximum speed. Your answers choose what is ticked on the Customize page, a grouped
  list (Surface software, Sleep, Power, Memory, Performance) with a description pane that says what each item does, whether
  it needs a restart, whether it makes the computer hotter, and what it can't be combined with. Ticking something that
  clashes with another item unticks the other and tells you. Nothing changes until you press the button, and you are
  still asked before each step.
- **Download the newest Kubuntu from the app.** The installer-image card has a Download button that reads Canonical's
  image server, picks the newest release (or the newest long-term-support one), downloads it, and keeps it only if
  its SHA-256 matches and, where gpgv is installed, the checksum list's Ubuntu signature checks out. A copy already
  in the folder is reused. Adding the Surface setup now works with any Kubuntu 26.04 or newer, not only 26.04.

### 0.16.0

- **CPU limit with Secure Boot on (Surface Book 2).** The fix needs a module signed with an enrolled key, and
  before this it simply stopped when none existed, so the CPU stayed at 1.6-1.7 GHz. Applying it now makes a signing
  key, queues it for enrolment and tells you the one-time step: restart, choose Enroll MOK on the blue screen, type the
  password shown, then apply the fix again. The password hash is not kept on disk. The module source was also
  compiled against the 7.3.9-1 and 7.3.9-2 Surface kernel headers to check that it builds.
- **Bug log.** Every error the app runs into is now recorded, in a file for the window
  (`~/.local/state/surface-companion/errors.log`) and one for the background and update services
  (`/var/log/surface-companion/errors.log`). That covers errors nothing else caught (in the window, in worker
  threads and in the services), failed jobs and updates, failed calls to the service, and fix checks that broke.
  Software & Updates has a "Bug log" card: a count, View, Copy report, Save report and Clear. Your user name, computer
  name and home folder are removed before anything is written. Nothing is sent anywhere. A first-time error shows one
  notification (at most one every ten minutes), and the diagnostics bundle now includes the error log and the action
  log.

## 0.15.6

Milestone release. Brings together 0.15.0 to 0.15.6; each version's changes are below, newest first.

### 0.15.6

- **Wild OS (and other Debian bases) are recognised properly.** The package was checked to install and start on a
  clean Debian 13, which Wild OS is built on. Wild OS is named in the supported list, and a Debian-based system that
  leaves `ID_LIKE` out of `/etc/os-release` is no longer treated as an unrecognised guess with a warning. Untested on
  Wild OS itself; the hardware checklist lists what to try.

### 0.15.5

- **"Restart Steam to finish setup" button.** When Steam is open and some games still need the gamescope launch
  option (it can only be written while Steam is closed), the Steam card shows this button. It asks first, closes Steam,
  sets the games up and opens Steam again. It refuses while a game is running, and says so if Steam won't close.
- The Steam card no longer tells you to restart Steam after changing a setting: changes (and switching it off) already
  apply to the next game you start. Only the one-time setup of each game waits for Steam to be closed.

### 0.15.4

- **Change logs for the app and the kernel.** Software & Updates has a "What's new" card. "App changes" shows this
  app's history (the full CHANGELOG is now installed with the package). "Kernel changes" shows the linux-surface kernel's
  history: the project publishes no release notes, so it lists the repository's commit titles under the release that
  first shipped them, without the Arch, Fedora and other-kernel-series noise, and keeps the last list for offline use.
- The kernel card now says when the running kernel isn't the one that starts next ("Restart to switch").

### 0.15.3

- README has a screenshot of every page, taken from the running app.
- Small layout tidy-ups: the stutter recorder and kernel cards no longer leave an empty gap, and the System test page
  shows no empty "Health check" card until a check has run.

### 0.15.2

- **The graphics-chip-per-app list is folded away.** It starts closed with a one-line summary ("4 on NVIDIA, 8 on
  Intel"); opening it shows a search box and a short scrolling window instead of a page-long list.
- **Updates say what they are doing.** The Automatic updates card shows a live line and progress bar while an update
  runs ("Looking for new Surface packages", "Downloading Surface Companion 0.15.2 (40%)", "Installing 3 Surface package
  updates"). The finished notification names the packages that changed.
- **Jobs show progress.** The window for installs, fixes and other jobs now has a progress bar (moving, or the real
  percentage when the output gives one), the time so far and the latest step in plain view, and ends with
  "Done." or "Failed: …".
- **Fixed: the Software & Updates page failed to draw** when Surface packages were installed but the linux-surface
  repository was missing (a variable was used before it was set; present since 0.2.0). It now shows the "repository isn't
  set up" banner as intended.
- Removed unused imports and variables found by a lint pass, and added the Gaming and kernel features to the README
  and the hardware test checklist.

### 0.15.1

- **Lower game resolutions for gamescope.** Three new choices for the game resolution: Low (42%), Ultra performance
  (33%) and Minimum (25%), for weak graphics chips and the heaviest games. Auto mode still never goes below 50%.
- **Delete old kernels.** The kernel card has a "Delete N old kernels" button (Debian and Ubuntu). It lists them first
  and removes their image, headers and modules. The running kernel, the one chosen to start and the two newest of each
  kind (Surface, generic) are always kept, and it refuses if removing them would take any other package along.

### 0.15.0

- **Roll back to an older kernel.** Software & Updates has a new "Kernel and rolling back" card listing the installed
  kernels. "Start this one" makes GRUB start that kernel from now on (Debian and Ubuntu with GRUB); later updates still
  install newer kernels but they no longer become the one that starts, until you go back to the newest. The
  update notification now says where to find this when an update brought a new kernel.

## 0.14.6

Milestone release. Brings together 0.12.0 to 0.14.6; each version's changes are below, newest first.

### 0.14.6

- **Surface Book 2: gamescope now starts in a clean graphics environment.** The crash note from the Book 2 shows
  gamescope still picking the GTX 1050 and failing, even with three offload settings removed and the Intel chip
  requested, so something else in Steam's environment points it at NVIDIA. Every graphics or library setting
  (`VK_*`, `MESA_*`, `LD_*`, `DRI_*`, `__NV*`, `__GLX*` and a few more) now goes to the game instead of gamescope,
  and the crash note lists what was moved, so the cause shows up if this isn't it.

### 0.14.5

- **Surface Book 2: gamescope is now told which graphics chip to use.** A test on the Book 2 showed gamescope runs
  fine on its own, and crashes only when it can see the NVIDIA settings: it picks the GTX 1050, then fails to
  create its Vulkan device and window. 0.14.4 removed three of those settings; this also removes `DRI_PRIME` and
  starts gamescope with `--prefer-vk-device` set to the chip that drives the built-in screen, so nothing in the
  environment can move it. The game inside still runs on NVIDIA.

### 0.14.4

- **Surface Book 2: gamescope no longer starts on the NVIDIA chip.** Two crash reports from the Book 2 (Mafia II and
  Half-Life 2) show gamescope aborting while it starts, with the NVIDIA offload settings in its environment; the
  same gamescope with the same options runs fine on the Intel-only Surface Laptop 3. gamescope now starts without
  those settings, so it works on the chip that drives the screen, and only the game inside it is moved to NVIDIA.
  I haven't been able to try this on a Book 2.

### 0.14.3

- **If gamescope crashes while starting a game, the game now starts without it.** A crash report from the Surface
  Book 2 showed gamescope aborting at start-up with NIS scaling on a hybrid-graphics laptop, which left the game not
  opening at all. When gamescope dies from a signal within 15 seconds, the launcher starts the game normally instead,
  writes what gamescope said to `~/.local/state/surface-companion/gamescope-failure.txt`, and the Steam card shows
  the one-line reason until gamescope next runs properly. A game that exits on its own, even with an error, is never
  started twice.

### 0.14.2

- **Installing gamescope is sturdier, and says what went wrong.** On Debian-family systems it now waits up to five
  minutes for another package manager (Discover, an update running in the background), refreshes the package lists if
  gamescope isn't in them, and says plainly when the sources don't offer it (Ubuntu needs "universe"). A failed
  command in any fix now includes apt's own error line instead of only "failed (100)".
- **The Steam upscaling card follows what is installed.** gamescope is also found in /usr/local/bin and ~/.local/bin,
  not only on the session's PATH, and the card notices an install by itself without reopening the page. A save
  that fails shows a message instead of doing nothing, and the card says that the size and scaler boxes are locked
  while the automatic setting is on.

### 0.14.1

- **The stutter recorder now reads the built-in Intel graphics.** It records their clock against the maximum and the
  reasons the chip gives for slowing down (power limits, temperature, current limits), and names them in the report.
  On a machine with no NVIDIA chip it no longer says the game "may not have been running on" one.

### 0.14.0

- Steam upscaling per game: each game starts in gamescope instead of all of Steam being wrapped.

### 0.13.3

- Steam upscaling: gamescope's console session is hidden from Steam in normal-window mode (second attempt).

### 0.13.2

- **Fixed: "Normal Steam window" still opened Big Picture.** gamescope's Steam integration switch (`-e`), which makes
  Steam open in Big Picture, is now only used in Big Picture mode.

### 0.13.1

- **Steam upscaling has an automatic mode, on by default.** It looks at the graphics chip (NVIDIA generation, or the
  built-in Intel graphics) and the screen's size, and picks the game resolution and FSR scaling for them, the way
  the Steam Deck is tuned for its own screen. It is upscaling only; it doesn't make extra frames. The card says what
  it picked. Turn it off to choose the resolution and scaler yourself. Anyone who had saved manual choices keeps
  them in the file but gets the automatic pick until they switch it off.
- **Fixed: turning Steam upscaling on failed with "No such file or directory: ~/.local/share/applications/steam.desktop".**
  Steam's own installer leaves a broken link at that path. It is now replaced; a link you made yourself is left alone.
- **The open window restarts itself after an update.** Once the package manager has finished and the installed
  version differs from the one running, the app restarts into the new version (back in the tray if it was hidden).
  A copy run from a source checkout is never restarted.

### 0.13.0

- **Steam in gamescope, with FSR for every game (opt-in).** Cores & graphics has a new "Steam with upscaling"
  card, and the Fixes page has matching fixes (one installs gamescope). When on, Steam's menu entry starts Steam
  inside gamescope, so every game launched from Steam inherits it with no per-game launch options. Games draw at a
  share of the screen (ultra quality 77%, quality 67%, balanced 59%, performance 50%, or native) and gamescope scales
  them up to the screen's own mode with FSR (or NIS, linear or nearest), so the panel stays on its native
  resolution instead of switching modes. Also: sharpness, frame rate limit, the MangoHud overlay when installed, and
  Big Picture or a normal Steam window. It steps aside when gamescope is missing, when Steam is already running
  (links like steam://rungameid still work), when already inside gamescope, and for a silent tray start. Works
  together with the graphics-chip choice (NVIDIA runs gamescope and the game). Flatpak Steam isn't covered. Not run
  on real hardware yet.

### 0.12.1

- **CPU current limit fix now defaults to 35 W** (was 30 W). You can still pick 15 to 40 W. If you applied it at 30 W,
  it stays at 30 W until you undo it and apply it again.

### 0.12.0

Not run on a real Surface Book 2 yet; see [the hardware checklist](docs/HARDWARE-TESTS.md).

- **Power limits can go up as well as down (opt-in).** Performance → Power & heat has a new "Max performance" preset
  and an "Allow power above the firmware's" switch, per power source. Both ask first. They raise the sustained and
  burst power limits (PL1 and PL2) to at most 28 W and 40 W, or to what the firmware already uses if that is higher.
  The throttle temperature is never raised, so the CPU still protects itself. If the firmware locks a limit, the
  error says so. Default still leaves everything as the firmware set it.
- **Surface Book 2: CPU stuck below 2 GHz under load.** The firmware sets the CPU's peak current limit (PL4, MSR
  0x601) lower than the power limits and Linux never raises it. A new opt-in fix raises it to 30 W (pick 15 to 40),
  at every boot and after sleep. It changes only the limit field of the register and does nothing if the register
  reports itself locked. It makes the CPU hotter, so it is off by default and unticked in first-run setup. Undo puts
  the original value back.
  - Secure Boot off: uses msr-tools (installed if missing) and a small boot-and-resume service.
  - Secure Boot on: the kernel forbids writing CPU registers from user space, so a tiny DKMS kernel module does the
    write instead. It needs a signing key that is enrolled in the firmware (the NVIDIA driver setup creates one).
  - Optional and separate: add `msr.allow_writes=on` to the kernel command line to silence the kernel's harmless
    "unrecognized MSR write" warning.
  - Known gap: that bits 12:0 hold the limit comes from the Linux RAPL driver, and the lock bit (31) is a precaution;
    the public Intel manual does not document this register.

## 0.11.1

Milestone release. Brings together 0.10.0 to 0.11.1; each version's changes are below, newest first.

### 0.11.1

- **Updates from the app store:** installing this package adds the project's signed update repository, so Discover or
  GNOME Software offers new versions with your other updates (Ubuntu, Kubuntu and Debian). Remove
  `/etc/apt/sources.list.d/surface-companion.sources` if you'd rather not.

### 0.11.0

The NVIDIA, Surface Book, Fedora and Arch parts are covered by automated tests but have not been run on real
hardware yet. See [the hardware checklist](docs/HARDWARE-TESTS.md).

- **No more repeated "reapplying" errors:** a saved setting that is already in place is left alone, and one your
  computer can't take right now is kept for later and mentioned once. If a file on your computer is blocking the
  performance-mode driver, the Performance page names it.
- **Setup asks first:** you're asked before each step (or choose "Apply all"), can preview it, and everything is
  written to a log. A new install changes nothing until you've been asked.
- **Base setup:** the performance profile follows the charger, GRUB starts the Surface kernel by default, a file
  blocking the performance-mode driver can be undone with one click, and libwacom-surface installs on Ubuntu 26.04
  again.
- **Fixed: wrong thermal config.** Surface Laptop 3 and 5 were given the Laptop 1's thermald settings, which slow
  the CPU from about 50 °C. A config is now offered only for the model it was written for; if you applied it, undo
  "CPU throttles hard when hot" on the Fixes page.
- **Surface Book:** setup installs the detach daemon and makes sure its three kernel modules load.
- **NVIDIA:** setup offers the driver. Fedora adds RPM Fusion (you approve it), Arch builds the 580 driver with your
  AUR helper, and Arch's newer cards now get the packages that exist. Steam starts on the NVIDIA GPU without launch
  options. If `nvidia-smi` finds no GPU, the Fixes page says which driver has it.
- **Fixed:** runtime power management is no longer offered for the Surface Book 2's Pascal GPU.
- **GPU disconnect warning:** if the NVIDIA GPU drops off the bus (a loose Surface Book base), a notification tells
  you to save and reboot.
- **Tidier window:** seven sidebar entries instead of eleven, with related pages as tabs. The Home page shows what
  needs attention first, and fixes already applied take one line each.
- **Lighter in the tray:** the app checks the hardware four times less often while its window is closed.
- **App store listing:** the package now describes itself to Discover and GNOME Software. Updates through them are
  not available yet: the update repository still has to be published.
- **Graphics chip per app:** games and game launchers start on the NVIDIA GPU, everything else on Intel, and you can
  change any app on the Cores & graphics page. It applies the next time the app is started.
- **Processor cores:** turn cores or their second threads off and on, and see how busy each thread is.
- **Stutter recorder:** record while you play and get what was holding the machine back.
- **Cores & graphics page:** each core's speed, power limits, and the NVIDIA GPU's clock, temperature, power and
  what is holding it back. Where the GPU allows it, an optional clock offset in 15 MHz steps with Reset. Nothing is
  overclocked unless you set it.

### 0.10.0

- **One password, no more prompts:** a new switch under Software & Updates stops the app asking for your password
  before system changes. It asks once to turn on, and the first-login setup from the install drive turns it on for
  you. While it is on, any program running under your account can make those changes without asking.
- **Install drive with Surface support** (Kubuntu 26.04): under Software & Updates, choose a Kubuntu image and add
  Surface setup to it, then write it to a USB stick. The Surface kernel, iptsd, the Secure Boot key and this app are on
  the stick. After installing Kubuntu, a popup at first login installs them offline with one password and lets you
  keep Secure Boot or turn it off. Needs xorriso and squashfs-tools to build.

## 0.9.1

Milestone release. Brings together 0.5.0 to 0.9.1; each version's changes are below, newest first.

### 0.9.1

Automatic updates now touch Surface parts only.

- **Automatic updates** update only Surface Companion and the linux-surface packages you have installed (kernel,
  iptsd, libwacom-surface, the Secure Boot key, surface-dtx-daemon and so on). They no longer upgrade other system
  packages, Flatpak apps or firmware; leave those to your system's updater. Your existing choice for "System packages"
  carries over to the new "linux-surface packages" switch. On Arch nothing is upgraded on its own, because updating
  some packages without the rest is a partial upgrade.

### 0.9.0

Thermal limits, and a fix for waking from sleep.

- **Thermal limits** (Performance page, Intel models): Default, Balanced, Cool and Quiet presets, or your own throttle
  temperature, sustained and burst power and turbo, set separately for plugged in and battery. It can only lower the
  firmware's limits, and the service puts your choice back if something else changes it. Because some models ignore
  the temperature setting, the service also lowers the CPU's top speed while it is over your limit.
- Fixed in 0.8.0: after waking from sleep the service failed before restoring your saved settings or checking for
  updates.

### 0.8.0

Automatic updates and a high-temperature warning.

- **Automatic updates** (off until you turn it on, under Software & Updates): installs new Surface Companion releases,
  system packages including linux-surface, Flatpak apps and firmware in the background without a password. It runs
  after start-up, at login, after waking and every 12 hours, and a notification says what was updated and whether to
  restart. It never restarts by itself, never removes packages on Debian-based systems, waits when the battery is below
  30% or the connection is metered, and only updates firmware on mains power. Discover and other software centres are
  refreshed afterwards. A software source that fails to refresh is skipped and named instead of blocking the rest.
- **High temperature warning:** a notification when the CPU stays at 90 °C or more for a minute.

### 0.7.0

A Plasma widget, and a tray icon that works on Wayland.

- **Plasma widget:** on KDE Plasma 6, add "Surface Companion" from Add Widgets for a native popup: temperatures with
  bars and a recent CPU graph, fan speed, performance mode buttons, the keyboard backlight and, on a Surface Book,
  Detach screen. The tooltip shows temperatures and fan speed. It uses a new `surface-companion-ctl` command and
  hides whatever your Surface doesn't have.
- **Tray icon fix:** clicking the tray icon did nothing on Wayland, because the quick panel was a popup window that
  Wayland refuses to open. The tray icon now has a normal right-click menu (readings, performance mode, keyboard
  backlight, Detach, Open, Quit) and a click opens the window again. The quick panel from 0.6.0 is gone.
- Only one window: starting the app again, or using the widget's buttons, brings the running window forward.
  `surface-companion --page NAME` opens a page.

### 0.6.0

The tray icon gets readings and a quick panel, and the GPU temperature is shown.

- **GPU temperature:** the temperature panel shows the NVIDIA GPU's temperature on devices that use the proprietary
  driver (Surface Book 2 and 3), read with `nvidia-smi`. It is only read while the GPU is already awake, so a powered-down
  GPU is never woken just to be measured.
- **Tray quick panel:** hovering the tray icon shows temperatures and fan speed. Clicking it opens a small panel with
  performance mode buttons, the keyboard backlight, a recent temperature graph and, on a Surface Book, a Detach button
  (it uses the same GPU-in-use check and confirmation as the Book page). Double-click opens the full window.

### 0.5.0

Surface Book 2 extras, and a way to carry the Surface kernel to a fresh install.

- **Screen rotation sensors:** the Touch & Pen page shows the accelerometer, ambient light sensor, tablet-mode switch
  and whether `iio-sensor-proxy` (which turns the accelerometer into automatic rotation) is installed, and installs it
  on models that have an accelerometer. A new system test check says the same.
- **Every battery:** devices with more than one battery (the Surface Book keeps one in the screen and one in the
  keyboard base) now show a combined reading weighted by capacity plus one line per battery, with its own health and
  cycles. The system test judges health by the weakest battery, and a charge limit is set on every battery that supports
  one. Single-battery devices look exactly as before. Not yet seen on a real Surface Book.
- **New fixes for the Surface Book's NVIDIA GPU** (optional; from the Surface Hotplug wiki and the detach daemon's docs):
  - *Let the NVIDIA GPU power down when idle:* the wiki's udev rule and driver options for runtime power management and
    D3cold. Needs a restart.
  - *Stop nvidia-persistenced from keeping the GPU awake* and *Let the NVIDIA driver sleep and wake with the device*
    (enables its suspend, hibernate and resume services).
  - *Refuse to unlock the screen while the NVIDIA GPU is busy:* a detach handler for `surface-dtx-daemon` that keeps
    the stock handler's USB unmounting and aborts the detach (the documented non-zero exit) while programs use the GPU.
    **Untested on hardware.** It only replaces the stock handler line in the daemon's configuration, never one you
    changed, and undo restores it. `surface-companiond --dgpu-users` prints the programs and exits 1 if there are any.
- The Surface Book page shows how to run a program on the NVIDIA GPU when its driver is loaded.
- **New fix, Ignore touch while the pen or a palm is on the screen (optional):** `DisableOnStylus` and
  `DisableOnPalm` for the touchscreen in an iptsd drop-in file.
- **Prepare another Surface (Software & Updates, Advanced view):** writes a folder for a USB stick with a script that
  adds the linux-surface repository and installs the kernel, touch support, Secure Boot key and (on a Surface Book)
  the detach daemon on a system you have already installed, plus the app's `.deb` for the Debian family (downloaded
  from the release and checked against its published checksum). The script is generated from the app's own install
  plan, checks the signing key's fingerprint before using it, refuses a different distribution, and has `--dry-run`.
  It doesn't change your installer or its ISO.
- **Write an installer to a USB stick (Software & Updates, Advanced view):** writes a distribution's `.iso` to a USB
  stick and checks the stick against the image. It erases the stick, so the service re-checks everything itself: only
  USB disks (never internal drives or a disk with `/`, `/boot`, `/home` or swap mounted), only a real ISO 9660 image,
  the exact device path typed to confirm, an exclusive open, and an optional SHA-256 check first. **Untested on a real
  stick.**

## 0.4.3

Milestone release. Brings together 0.3.0 to 0.4.3; each version's changes are below, newest first.

### 0.4.3

- The Surface Laptop 3 webcam advice now says the camera tops out at 640×480 without MJPEG and gives 1280×720
  only as MJPEG (checked with ffmpeg on a Surface Laptop 3), and where to pick MJPEG in OBS and ffmpeg.

### 0.4.2

- "Keyboard doesn't wake the device" now says that battery and charger updates will wake the device too.
- When "Prevent battery/charger wakeups during sleep" is applied by a udev rule you wrote, the keyboard fix's
  conflict message names that file instead of telling you to undo a fix the app didn't apply.

### 0.4.1

- **New fix, Prevent battery/charger wakeups during sleep (optional):** on Surfaces whose keyboard hangs off the
  Surface Aggregator, battery and charger status events fire its wake interrupt (IRQ 14 on a Surface Laptop 3) and end
  s2idle every few minutes. This turns wake off for the device bound to `surface_serial_hub` (found through the
  driver, not by name) now and at every boot with `/etc/udev/rules.d/99-surface-sam-nowake.rules`. Keyboard and touchpad
  no longer wake the device; the lid and power button still do. A rule you wrote that does the same counts as applied.
  The Fixes page says when the rule and the live setting disagree.
- **Changed:** "Keyboard doesn't wake the device" is no longer recommended, so automatic fixes don't turn that wake
  source back on. It turns on the same wake source and is now marked as conflicting while the new fix is applied;
  applying the new fix removes its rule.

### 0.4.0

### Automatic fixes and repair after updates

- **Fixes are applied automatically, for every user.** The service applies the recommended fixes for this model, and
  any optional fix marked "Keep applied", a minute after start-up, once a day and after software updates. Per-user fixes
  are applied by the app at each login, so accounts created later are covered too. On by default; switch it off on the
  Fixes page (administrator password).
- **Repair after updates:** apt (`/etc/apt/apt.conf.d/80surface-companion`), pacman (`/etc/pacman.d/hooks`) and
  kernel-install (`/etc/kernel/install.d`) hooks start `surface-companion-repair.service`, which waits for the package
  manager to finish, restores your saved settings and puts back any fix an update undid. On Fedora only new kernels
  trigger it; the daily check covers other updates.
- Undoing a fix by hand is remembered and the fix is not applied again until someone applies it by hand. A fix that
  fails twice is held and shown with its error and a "Try again" button.
- Fixes that need a restart are applied and announced in a notification; the computer is never restarted.
- **New fix, Fedora boots the wrong kernel after updates (recommended):** installs and enables linux-surface's
  `linux-surface-default-watchdog.path`, which sets the surface kernel back as the default when `/boot` changes.
  Undo disables the unit and leaves the package.
- **New fix, CPU microcode and firmware packages (recommended):** installs the microcode and `linux-firmware` packages
  the wiki asks for, only the missing ones (Debian, Ubuntu, Fedora and Arch names).
- **New fix, Surface Book detach daemon on for everyone (recommended on Book 2 and 3):** installs
  `surface-dtx-daemon` when the linux-surface repository is set up, enables it and enables its per-user helper for
  every account with `systemctl --global`.
- **New fix, Clock is wrong after starting Windows (optional):** `timedatectl set-local-rtc 1`, shown only when a
  Windows boot loader is found. Undo sets it back to UTC.
- **New fix, Firefox touch scrolling on X11 (optional):** adds `MOZ_USE_XINPUT2=1` to `/etc/environment` with a marker
  line; undo removes only those two lines and refuses to touch a setting you added yourself.
- **Per-model fixes from the wiki's device pages** (optional unless noted, and each marked "Untested on hardware"
  where it comes from a single user's report):
  - Surface Pro 9 and Laptop 6: `pci=hpiosize=0` for the ACPI "No handler or method for GPE" flood that overheats
    the CPU; recommended only when the flood shows in this boot's kernel log.
  - Surface Pro 9: hibernate (`HibernateMode=reboot` drop-in) and touchscreen calibration (`/etc/iptsd.d`).
    The disk-unlock keyboard fix now explains that it also fixes the Pro 9's unreliable power and volume buttons.
  - Surface Pro 10: `i915.enable_psr2_sel_fetch=0` for freezes on sleep. Surface Laptop 4 (Intel):
    `i915.enable_guc=3` for lower idle power. Surface 3: `snd_intel_dspcfg.dsp_driver=2` for audio.
  - Surface Laptop Studio: touchpad pressure quirk (recommended; the wiki's documented fix), keyboard in slate
    mode on Wayland, NVIDIA stuck at 10 W, 48 kHz PulseAudio. Quirks go in their own marked blocks in
    `/etc/libinput/local-overrides.quirks`; undo removes only those blocks.
  - Surface Laptop Studio 2 with iptsd 3.1.1 or older: hide the duplicate raw touch devices, iptsd palm rejection
    and the libinput size quirk.
  - Surface Laptop Go: reload the touchpad driver after hibernate. Surface Go 4: the UFS drivers join the
    initramfs module list.
  - Surface Go 1 to 3 and Pro 5 with LTE: a boot service that sets the modem's buffer sizes and restarts
    ModemManager, finding the interface instead of assuming its name.
  - Surface Pro 5 contrib sysctl settings, Surface Dock with TLP (`USB_DENYLIST`), PulseAudio `speex-float-5`.
- **New advisories** for what the wiki documents but the app shouldn't change by itself: Surface Laptop 6 shutdown
  (`acpi_osi="Windows 2022"`), Laptop 4 AMD IOMMU and audio, Go 2 deep sleep, Go 1/2 SD reader and boot order,
  Go 1 UEFI 1.0.34.0, Surface 3 LTE SIM, Pro 9 Secured-core, Pro 8 UEFI and upside-down camera, Pro 10 Secure Boot
  keys, Laptop Studio 2 sleep hang (fix pending upstream), Studio touch after pen, Laptop 3 webcam MJPEG.
- **New fix, Compressed swap in memory (zram) (recommended):** sets up zram with zram-generator, sized by installed
  memory: all of RAM up to 8 GB, half from 8 to 16 GB, a quarter (at most 8 GB) above that; zstd, swap priority 100,
  `vm.swappiness=180` and `vm.page-cluster=0`. With no disk swap at all it adds a 2 to 4 GB `/swapfile` behind zram
  (ext4 and xfs only, and only with 10 GB left free). Any existing zram setup, including Fedora's default and a
  `/etc/systemd/zram-generator.conf` you wrote, counts as applied and is left alone. Undo removes the config, the
  sysctl file and the swap file and restores the kernel defaults; the package stays.
- **New fix, Set up hibernation (optional):** creates `/swapfile-hibernate` as large as RAM (ext4, xfs or btrfs), adds
  `resume=` and `resume_offset=` to the kernel command line and makes the initramfs resume (initramfs-tools and dracut
  config; mkinitcpio needs a `resume` or `systemd` hook and says so). Refuses while Secure Boot keeps the kernel in
  lockdown or with less than RAM plus 10 GB free, and rolls everything back if a step fails.
- The Fixes page shows the switch, fixes waiting for a restart, held fixes and (in Advanced view) recent history with a
  "Check now" button.

### Surface Book 2 and Marvell 88W8897

Sources: linux-surface wiki pages Surface-Book-2, Supported-Devices-and-Features and Camera-Support.

- **Surface Book detach daemon:** the Surface Book page and System test now show whether `surface-dtx-daemon` is installed
  and running, with a button to enable it after installing.
- **Detaching with the NVIDIA GPU in use:** before detaching, the app lists the programs holding the discrete GPU. You can
  cancel (the default) or choose "Detach anyway". The service refuses a detach with GPU users unless it is forced.
- **Replaced the fixed Wi-Fi/Bluetooth advisory with three live ones**, shown only when they apply: Wi-Fi unreliable while
  Bluetooth is on and connected at 2.4 GHz; paired Bluetooth LE devices block power saving; WPA3 (SAE) networks, which the
  Marvell card cannot use.
- **Cameras:** Surface Book 2 13.5" is listed, the 15" is marked unconfirmed, and the IR camera is shown as not supported.
- **New fix, Camera access (video group):** adds the person at the machine to `video`, only when exactly one person is
  logged in. Undo removes only a user this app added.
- **New fix, Virtual camera (optional):** pick a libcamera camera and it sets up `v4l2loopback` as `/dev/video42`
  with managed `modprobe.d` and `modules-load.d` files and a user unit in `/etc/systemd/user/`. A switch on the Cameras page
  starts and stops it. Installs the package on Debian and Arch families. On Fedora it explains RPM Fusion instead of
  automating it, and with Secure Boot on it refuses with instructions rather than install an unsigned module. Undo removes
  the files, unit and loaded module and leaves the package installed.
- **New advisory:** Firefox needs the PipeWire camera option for libcamera cameras.
- **New fix, Wi-Fi card not recognised (Arch):** installs `linux-firmware-marvell`, which the wiki says the Marvell card
  needs on Arch. Shown when the package is installed or available in the repositories.
- **New advisory, Fedora Atomic hangs at boot (Surface Book 2):** every Fedora Atomic variant hangs at "Switch Root"
  (wiki; Bazzite issue 3456). Shown on image-based Fedora only.
- **New advisory, Suspend drains the battery (Surface Book 2):** the firmware offers only s2idle (linux-surface issue
  1562, no confirmed fix). Points to hibernate and says why `noapic` is not recommended. Shown only while s2idle is the
  only sleep mode.
- The NVIDIA detach advisory now links the Surface Hotplug wiki.
- **Performance:** on a Surface Book on battery, a note says the dGPU performance mode only takes effect on AC power.

### Wake, screen, keyboard and NVIDIA fixes

Found by hand-testing on a Surface Laptop 3 (Intel, Kubuntu 26.04, linux-surface 7.2.15-1-surface).

- **Fixed:** "Closing the lid wakes a sleeping device" (blacklists `surface_gpe`) was offered on every Surface that has
  the module, and on the Surface Laptop 3 it breaks lid wake. It is now offered only on the Surface Pro 4 and 5. If it
  is already applied on another model it stays visible, with a warning, so it can still be undone.
- **New fix, Opening the lid doesn't wake the device:** loads `surface_gpe` at every boot
  (`/etc/modules-load.d/50-surface-companion-gpe.conf`, plus a udev rule that sets its wakeup flag where the kernel has
  one) and loads it now. Recommended on Surface Laptop 1 to 3, Surface Book 2 and 3, and Surface Pro 6 and 7. It excludes
  the Pro 4/5 fix: if one is applied the other shows as "Conflicts", and the service refuses to apply it. Counts as
  applied when the module is loaded and not blacklisted, whoever arranged it. On the Surface Laptop 3 the kernel gives
  `surface_gpe` no `power/wakeup` file at all, so there the loaded module is what matters and the wakeup flag is only
  written where the file exists.
- **New fix, Screen stays black after waking (Intel PSR):** adds `i915.enable_psr=0` to the kernel command line with the
  same bootloader helpers as `reboot=pci`. Intel CPUs only; recommended on the Surface Laptop 3. Counts as applied if
  the argument is on the running command line or already in the bootloader configuration. Undo refuses to touch an
  argument you added to the bootloader by hand and says where to remove it.
- **Fixed:** with the GRUB drop-in method, adding a second kernel argument replaced the first one in
  `/etc/default/grub.d/50-surface-companion.cfg`. Arguments now accumulate, and each fix removes only its own.
- **New fix, Keyboard doesn't wake the device:** on Surface laptops whose keyboard is on the Surface Aggregator, finds the
  serial device by its driver (`surface_serial_hub`), not by name, writes a udev rule for it and enables wakeup now.
  Recommended from the Surface Laptop 3 on.
- **New fix, Keyboard doesn't wake the device (Surface Book keyboard base):** the same for the Surface Book 2 and 3's
  USB keyboard base (Microsoft HID keyboard, built in). **Untested on hardware**; optional, never recommended.
- **New advisory:** close anything using the NVIDIA GPU before detaching a Surface Book 2 or 3.
- **Fixed, NVIDIA driver on Pascal GPUs:** the open kernel modules that `ubuntu-drivers` usually recommends do not
  support Pascal. For a GPU with a PCI id below 0x1e00, or any Surface Book 2, the plan now installs the proprietary 580
  branch (`nvidia-driver-580` and `nvidia-dkms-580`) whatever `ubuntu-drivers` recommends, and says why. Debian is refused
  when its driver is newer than 580. On Arch the 580 branch exists only in the AUR (`nvidia-580xx-dkms`,
  `nvidia-580xx-utils`), so the plan explains that instead of a `pacman` step that would fail.
- **surface-dtx-daemon is now for the Surface Book 2 and 3.** After installing it the plan enables
  `surface-dtx-daemon.service`, and `surface-dtx-userd.service` with `systemctl --user` for each person logged in (the
  next login if nobody is). The Software page shows whether they are running and offers "Enable services" if not.
- Fix status can now be "Conflicts", shown without an Apply button.

### Tested

Installed as a .deb on a Surface Laptop 3 (Kubuntu, linux-surface 7.3.6): the service applied the missing keyboard-wake
fix a minute after start, the apt hook started the repair unit, and turning keyboard wake off outside the app was put
back by the repair unit. Everything else, including every fix for other models, is covered by unit tests with fake
hardware only. The pacman and kernel-install hooks and the per-user login run have not been run on a real system.

### 0.3.0

- **System test** page. A read-only health check of 18 things (Surface kernel, Surface Aggregator, keyboard and
  touchpad, touchscreen and pen service, brightness, performance profiles, battery health, temperatures and throttling,
  missing firmware, Surface driver errors in the kernel log, Wi-Fi, cameras, discrete GPU, sleep, services, Secure Boot
  key, update source, disk space), each Pass / Warning / Fail / Skipped with a plain explanation and a link to where to
  fix it.
- **Hands-on tests** (press, plug, listen, look; nothing is changed): keyboard (every physical key lights up, by
  hardware key code so it works with any layout), mouse / touchpad / touchscreen, speakers (left, right, both tones),
  ports (live plug and unplug events for USB, USB-C, display outputs and the audio jack), camera (one test photo from
  the camera you pick; kept only in a temporary folder), and a Surface Book screen detach / Type Cover keyboard detach
  test that only watches and never detaches anything itself.
- **Stress test** (Advanced view): loads every CPU core for 30 to 120 seconds, shows temperature, clock speed, fan and
  throttling, and stops by itself above 95 C. Refuses to start on a low battery.
- Copy or save a plain-text report for bug reports.
- Fixed, found by running the new test on a real Surface Laptop 3:
  - The "Device wakes up in a bag" fix never worked: its script had the app's marker line above `#!/bin/sh`, so
    systemd failed with "Exec format error". The shebang is now always the first line, and the fix shows as not applied
    until it is re-applied, so Apply repairs an existing broken install.
  - "Restart touch service" said iptsd was not installed when no instance was running (the normal state after a resume
    or device reset). It now finds the Intel touch controller and starts iptsd for it.
  - Touchpads were counted as touchscreens when deciding whether iptsd is needed.

## 0.2.2

Milestone release. Brings together 0.2.0 to 0.2.2; each version's changes are below, newest first.

### 0.2.2

- **System option everywhere the app can override something.** "System" means the app does not control it and
  gives back anything it changed.
  - Performance profile: new System choice (selected by default) and an Automatic choice with one profile for
    battery and one for plugged in, each of which can itself be System. The service switches when the power source
    changes and after resume.
  - Sleep: one "Let the system manage sleep" switch. Turning it on clears the saved sleep mode, removes the app's lid
    action file and puts the lid-wake setting back to what it was before the app first changed it.
  - Screen brightness: "Let the system control brightness" switch; while on, the app never changes brightness.
  - Charge limit: a Limit charging switch (Off = system, resets to 100%), and on devices whose battery driver offers no
    limit (Surface Laptop 3 does not), an unplug reminder notification at a level you choose instead.
  - Discrete GPU power: off now means the system decides.
- Keyboard backlight timeout: turn the backlight off after 5 s to 5 min without activity and back on when you return.
  Works the same on every desktop, including Wayland, because the service listens for input at device level. It only
  starts when you set a timeout, keeps nothing but the time of the last event, and never records what you type.
  Untested on real hardware (needs a Surface with a controllable keyboard backlight).

### 0.2.1

- NVIDIA graphics driver install for devices with a discrete NVIDIA GPU (Surface Book, Laptop Studio), on the Software
  page and the Surface Book page. It uses only distribution packages and the DKMS build, because linux-surface is a
  custom kernel: Ubuntu (driver recommended by `ubuntu-drivers` plus its `nvidia-dkms` package), Debian
  (`nvidia-driver`, needs non-free enabled), Arch (`nvidia-dkms`). Fedora is explained, not automated, since it needs the
  third-party RPM Fusion repository. With Secure Boot on, the install opens in a terminal so you can answer the key
  prompts. It shows the commands and notes first. Untested on real NVIDIA hardware.

### 0.2.0

- First-run setup: scans the device step by step (device, system, kernel, touch/pen/camera, fixes, updates), shows
  what you have, which linux-surface kernel is running, installed and available (and the newest published release),
  which features were found, and which fixes apply; then offers to set up the repository, install the kernel and
  touch/pen support, apply updates and recommended fixes (each step shows what runs and asks for your password).
  Unsupported systems are never set up from the wizard; they keep their full warning on the Software page. A guided
  tour follows. Reopen either from "Setup and tour..." at the bottom left.
- CPU, graphics and memory clock speeds with history (Advanced view): per-core CPU clock with governor and limit,
  Intel/AMD integrated graphics clock, memory in use, and the memory speed the firmware configured at boot. Linux has
  no live RAM clock on these machines, and the NVIDIA GPU is not polled so it can stay asleep.
- Simple and Advanced views (bottom left, remembered). Simple shows the essentials and only the recommended fixes;
  Advanced adds history graphs, all sensors, clock speeds, technical rows, community drivers and every fix.

## 0.1.3

- Fixed: "Keyboard at the disk-unlock screen" failed on Ubuntu with `dracut ... image generation failed for kernel
  6.14.0-15-generic`. dracut was installed beside initramfs-tools, and the app picked dracut even though this system's
  images are built by `update-initramfs`; `dracut --regenerate-all` then tripped over a leftover module folder from a
  removed kernel. The app now chooses the tool that actually owns the images in `/boot`, ignores kernel folders that
  have no kernel image, rebuilds dracut images one kernel at a time (a failure on an old kernel no longer fails the
  fix; the running kernel failing does), and rolls its config back if the rebuild fails instead of leaving the fix
  marked as applied.
- The fix now says it is only needed with an encrypted disk, and shows that note when `/etc/crypttab` has no entries.
- Undo also removes a leftover setting written by an earlier run that used a different tool.

## 0.1.2

- The "repository is not set up" warning in the update check now has a Set up repository button beside it.

## 0.1.1

- Fixed: updates were never found when the linux-surface repository had been wiped. A distribution upgrade can leave
  `/etc/apt/sources.list.d/linux-surface.list` behind but blank; the app only checked the file existed, reported the
  repository as set up, and said everything was up to date while the project's newest release was never visible.
  It now reads the file's real content (apt `.list` and `.sources`, dnf, pacman, zypper), shows "Set up repository"
  with a one-click repair, warns on Overview, and the update check says when it cannot see the repository or when
  refreshing it fails instead of reporting "up to date".

## 0.1.0 (unreleased)

First version.

- Controls: screen brightness, keyboard backlight, performance profile, sleep mode, lid behaviour, lid wake,
  battery charge limit (where the kernel offers one), Surface Book clipboard detach and discrete GPU power.
- Read-outs: temperatures, fan speed (when the kernel reports it), battery health, low-power idle residency,
  touch/pen devices, camera devices and drivers.
- Fixes page: workarounds from the linux-surface wiki, filtered to the device, each reversible.
- Software page: installs the linux-surface kernel, iptsd, libwacom-surface, Secure Boot key, surface-control,
  surface-dtx-daemon, thermald and the camera stack on Debian/Ubuntu, Fedora and Arch families, shows the exact
  commands first, and checks for and applies updates to those packages.
- Diagnostics bundle for bug reports.
- Live temperatures (CPU, chassis, SSD, Wi-Fi, GPU, battery), fan speed or fan level where the kernel reports one, and
  CPU thermal throttling, each with about five minutes of history, on Overview and Performance. All raw sensors on
  request. Tray tooltip shows CPU temperature and fan speed.
- Community camera drivers for Surface Pro 5 and Pro 7+ (pinned commits), behind a red warning dialog.
- Installing on unsupported systems (unrecognised distributions with a known package manager, image-based Fedora,
  openSUSE Tumbleweed) behind the same warning; the service refuses unless the warning was accepted.
- Debian package (`packaging/build-deb.sh`). The window also works on Qt older than 6.5 (light/dark inferred from
  the palette).
- Not included: a fan-curve editor. Surface fans are driven by the embedded controller and Linux has no
  interface to change the curve.
