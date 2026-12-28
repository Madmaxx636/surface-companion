# Surface Companion

> Unofficial community project. It is not made by, endorsed by or affiliated with the linux-surface maintainers or
> Microsoft. It builds on their published packages and documentation.

One app to control, fix and keep up to date a Microsoft Surface running Linux. It builds on the
[linux-surface](https://github.com/linux-surface/linux-surface) project and works on any desktop
(GNOME, KDE, XFCE, Cinnamon, ...): the window draws itself the same everywhere and follows your light/dark setting.

![Home in Advanced view, with live temperatures and clock speeds](docs/screenshots/home-advanced.png)

| | |
|---|---|
| ![First start: choosing what to set up](docs/screenshots/setup-results.png) | ![Fixes for your model](docs/screenshots/fixes-list.png) |

## Screenshots

Taken on a Surface Laptop 3 with Ubuntu 26.04 (KDE). Simple view hides the advanced controls; these show Advanced view.

| | |
|---|---|
| ![Home, Simple view](docs/screenshots/home-simple.png)<br>Home, Simple view | ![Performance and thermals](docs/screenshots/performance.png)<br>Performance and thermals |
| ![Cores and graphics, with Steam upscaling](docs/screenshots/cores-graphics.png)<br>Cores and graphics, Steam upscaling | ![Software and updates, kernel rollback](docs/screenshots/software.png)<br>Software, updates and kernel rollback |
| ![Power and sleep](docs/screenshots/power-sleep.png)<br>Power and sleep | ![Display and keyboard](docs/screenshots/display.png)<br>Display and keyboard |
| ![Touch and pen](docs/screenshots/touch-pen.png)<br>Touch and pen | ![Cameras](docs/screenshots/cameras.png)<br>Cameras |
| ![System test](docs/screenshots/system-test.png)<br>System test | |

## What it does

| Area | What you can do |
|---|---|
| Display & keyboard | Screen brightness, keyboard backlight |
| Performance & thermals | Surface power profile (Battery Saver / Recommended / Better / Best); live temperatures, fan speed and CPU throttling with a few minutes of history; every sensor on request; watt and temperature limits set separately for the charger, the battery and tablet mode |
| Memory | What is using it; compressed memory; compresses idle apps when memory runs low (on by itself at 8 GB or less); closes the biggest program before a full computer freezes |
| Power & sleep | Sleep mode (modern standby or deep), lid action, lid wake, charge limit, battery health, sleep/hibernate now |
| Touch & pen | Detect touchscreen and pen, a touchpad click test that shows where a missed click is lost, restart `iptsd`, install touch support, check the sensors behind screen rotation |
| Cameras | Which camera hardware you have, whether drivers, firmware and libcamera are in place, install camera support, a camera access (video group) fix, an optional virtual camera (v4l2loopback) with an on/off switch, IR cameras marked unsupported where they are, and (behind a warning) community camera drivers |
| Surface Book | Every battery (screen and base), detach the screen (warns first if the NVIDIA GPU is in use, then disconnects the GPU until the screen is back), see tablet/laptop/studio mode, detach daemon status, discrete GPU power, install NVIDIA's driver (DKMS, with a Secure Boot terminal route) |
| Fixes | Known workarounds from the linux-surface wiki, only the ones that apply to your model, each undoable, kept applied automatically and repaired after updates; live Wi-Fi/Bluetooth/WPA3 advisories for the Marvell card |
| System test | Read-only health checks, hands-on tests (keyboard, mouse/touchpad/touch, touchpad clicks, speakers, ports, camera, Surface Book detach or Type Cover), a timed sleep and wake test, a "does it work like Windows?" checklist, a CPU stress test with a heat cut-off, and a one-file diagnostic report |
| Gaming | Steam games in gamescope with FSR upscaling, per game and chosen automatically for your graphics chip (or by hand, from 100% down to 25% of the screen); the NVIDIA graphics chip for games on Surface Books |
| Software & updates | Add the linux-surface repository, install the kernel and drivers, check for and apply updates; start an older kernel if an update breaks something, and delete old kernels; make a setup folder for another Surface, download the newest Kubuntu and write an installer image to a USB stick (Advanced view) |

A tray icon gives one-click performance profile switching.

**First run.** The app checks your Surface, shows what it would set up (ticked where your model needs it), sets it up,
carries on after a restart if one is needed (for example to accept the Secure Boot key), tests everything and says what
works, then offers a short tour. Reopen it from "Setup and tour..." at the bottom left.

**Fixes stay applied, for everyone.** The service applies the recommended fixes for your model, plus any optional fix
you mark "Keep applied", by itself: a minute after start-up, once a day, and after every software update (apt, pacman
and kernel-install hooks start `surface-companion-repair.service` once the package manager is done). If an update undid
a fix the app applied, it is put back. Per-user fixes are applied at each login, so accounts created later get them
too. It never restarts the computer: fixes that need a restart are applied and you get a notification. Undoing a fix by
hand means it is not applied again; a fix that fails twice stops being tried and is listed on the Fixes page. This is on
from install; turn it off with "Apply fixes automatically" on the Fixes page (asks for the administrator password).

**You stay in charge of what the app controls.** Every override has a "System" choice (performance profile, sleep,
brightness, charge limit, GPU power) that hands control back to your desktop and firmware.

**Simple and Advanced.** Simple shows the essentials. Advanced adds live CPU, graphics and memory clocks, history
graphs, every sensor, technical rows, community drivers and all fixes.

### What it cannot do

- **Fan curve.** Surface fans are run by the embedded controller. Linux can read fan speed on some models but there
  is no interface to change the curve. The performance profile is the real lever, and `thermald` can shape CPU
  throttling (see Fixes).
- **Install everywhere.** Debian/Ubuntu, Fedora and Arch families are supported, including Debian-based systems such as
  Kubuntu, Linux Mint and [Wild OS](https://wildos.io) (Debian 13). Anything else is either installed
  behind a full-screen warning (see below) or refused with the reason.

## Unsupported systems and community drivers: at your own risk

Two things are allowed but never quietly. Each one opens a red warning that lists what can go wrong, has a
"Show what will run" section, and keeps the action button disabled until you tick "I understand the risks".
Cancel is the default button.

**Installing on a system linux-surface does not support**

| System | What happens |
|---|---|
| Distribution not recognised, but apt/dnf/pacman/zypper exists | The matching family's instructions are tried |
| Image-based Fedora (Silverblue, Bazzite, ...) | The wiki's `rpm-ostree override` recipe; undo with `rpm-ostree rollback` |
| openSUSE Tumbleweed | The wiki's community repository (one volunteer's build, trusts its key automatically); kernel and distro packages only |
| Not x86-64, openSUSE Leap, or no supported package manager | Refused, with the reason |

**Community drivers** (only the ones for your exact model are listed, on the Cameras page)

| Driver | Model | How it runs |
|---|---|---|
| [surface-kamera-treiber](https://github.com/EberhartLeberhart/surface-kamera-treiber) | Surface Pro 5 | The author's installer opens in a terminal and runs as you (it uses sudo itself) |
| [surface-ipu6-cameras](https://github.com/dmanresa-saes/surface-ipu6-cameras) | Surface Pro 7+ | The three DKMS kernel modules are built by the service. The rest of that project's pipeline is a manual playbook and is not installed |

Each driver is pinned to one exact commit. The app downloads that commit's tarball (never a moving branch), records
its SHA-256, and rejects archive path tricks. The service only installs drivers from this built-in list and only on
the matching model, even if something else asks it to.

## Install

Debian, Ubuntu and derivatives: download the `.deb` from the
[latest release](https://github.com/Madmaxx636/surface-companion/releases/latest) and open it in Discover or GNOME
Software. It adds the project's signed update repository, so later versions arrive with your other updates.

Or build the package yourself:

```bash
./packaging/build-deb.sh
```

```bash
sudo apt install ./dist/surface-companion_0.20.0_all.deb
```

Any distribution: the install script.

```bash
sudo ./install.sh
```

Needs Python 3, PyGObject, PyQt6 and polkit; the script installs them with apt, dnf, pacman or zypper unless you pass
`--no-deps`. `sudo ./install.sh --uninstall` removes it.

Once installed it is in the application menu and, on KDE, in System Settings under System. `man surface-companion` and
`man surface-companion-ctl` describe the commands.

## Update channels

- **Stable** (the default) gets milestone releases: builds that were tested and checked together.
- **Beta** gets every build as it is made, hotfixes first. Betas are marked as pre-releases on GitHub and can have
  rough edges. A beta is versioned as the next release plus a tag (for example `0.21.0~beta.1`), so the stable
  `0.21.0` always replaces it.

Switch under About, "Update channel". On Debian-family systems the beta channel also adds an apt source
(`/etc/apt/sources.list.d/surface-companion-beta.sources`, the `beta` suite), so `apt upgrade` and the software centre
follow it. Going back to Stable removes that source; the installed beta stays until a stable release is newer.
See `RELEASING.md` for how builds are cut.

## How it works

```
surface-companion  (your user, PyQt6)  --D-Bus-->  surface-companiond  (root, systemd service)
                                                     |-- sysfs / ioctl for hardware
                                                     |-- package manager for installs
                                                     `-- polkit checks every change
```

- Changing brightness, profile, sleep settings or detaching: allowed for the person sitting at the machine.
- Installing software and applying fixes: asks for an administrator password (polkit `auth_admin_keep`).
- The service re-applies your performance profile and sleep mode after resume, because firmware tends to reset them.
- Every fix writes only files it created (marked "Managed by Surface Companion"), refuses to overwrite yours, and can
  be undone. Software installs show the exact commands before they run. The repository signing key is checked against
  the published fingerprint before it is trusted.

## Development

```bash
python3 -m pytest tests                       # unit tests run against a fake sysfs tree
PYTHONPATH=src python3 -m surface_companion   # run the UI (read-only without the service)

# run the service on the session bus without root or polkit, against real hardware reads:
PYTHONPATH=src python3 -m surface_companion.daemon.service --session --insecure-no-auth &
PYTHONPATH=src python3 -m surface_companion --session-bus
```

`SC_SYSFS_ROOT` points everything at a fake tree; `SC_THEME=dark|light` forces a theme.

## Sources

Fix and package details come from the linux-surface repository and wiki: Installation-and-Setup, Known-Issues-and-FAQ,
Disk-Encryption, Camera-Support, Marvell-88W8897-quirks, Thermald-setup-and-configuration,
Intel-12th-Generation-Devices-Issues and the per-model pages. Each fix links to its source.
