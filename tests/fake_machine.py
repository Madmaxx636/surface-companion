"""A pretend Surface for tests that apply fixes: files under a temporary root, and commands that remember what they
did (packages, units, kernel modules, settings), so that each fix has something real to check afterwards.

Nothing here runs a real command. The hardware and software that only some computers have is all present at once, so
that every fix is offered on some model."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

OS_RELEASE = {
    "debian": 'ID=ubuntu\nID_LIKE=debian\nPRETTY_NAME="Ubuntu 26.04 LTS"\nVERSION_ID="26.04"\n'
              'VERSION_CODENAME=resolute\n',
    "fedora": 'ID=fedora\nPRETTY_NAME="Fedora Linux 43"\nVERSION_ID=43\n',
    "arch": 'ID=arch\nPRETTY_NAME="Arch Linux"\n',
}
KERNEL = {"debian": "7.3.10-1-surface", "fedora": "7.3.10-1.surface.fc43.x86_64", "arch": "7.3.10-arch1-1-surface"}
MISSING_TOOLS = {
    "debian": ("dnf", "pacman", "zypper", "rpm-ostree", "grubby", "kernelstub", "dracut", "mkinitcpio"),
    "fedora": ("apt-get", "pacman", "zypper", "kernelstub", "update-grub", "update-initramfs", "mkinitcpio"),
    "arch": ("apt-get", "dnf", "zypper", "kernelstub", "update-grub", "update-initramfs", "dracut"),
}
NEVER_THERE = ("nvidia-smi", "rpm-ostree", "pipewire-pulse", "surface-dtx-daemon")


def has_tool(family: str):
    return lambda name: name not in MISSING_TOOLS[family] + NEVER_THERE


def build(root: Path, family: str, model: str, cpu: str = "intel", secure_boot: bool = False) -> None:
    def put(path, text=""):
        f = root / path.lstrip("/")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)

    def folder(path):
        (root / path.lstrip("/")).mkdir(parents=True, exist_ok=True)

    kernel = KERNEL[family]
    put("/sys/class/dmi/id/sys_vendor", "Microsoft Corporation\n")
    put("/sys/class/dmi/id/product_name", model + "\n")
    put("/sys/class/dmi/id/product_sku", ("Surface_Pro_1796" if model == "Surface Pro" else model.replace(" ", "_")) + "\n")
    put("/proc/cpuinfo", f"vendor_id\t: {'AuthenticAMD' if cpu == 'amd' else 'GenuineIntel'}\nmodel name\t: x\n")
    put("/proc/sys/kernel/osrelease", kernel + "\n")
    put("/proc/sys/kernel/random/boot_id", "boot-1\n")
    put("/proc/sys/kernel/nmi_watchdog", "1\n")
    put("/proc/sys/vm/swappiness", "60\n")
    put("/proc/sys/vm/page-cluster", "3\n")
    put("/proc/sys/vm/dirty_writeback_centisecs", "500\n")
    put("/proc/meminfo", "MemTotal:        8000000 kB\nSwapTotal:             0 kB\n")
    put("/proc/swaps", "Filename Type Size Used Priority\n")
    put("/proc/modules", "surface_aggregator 1 0 - Live 0x0\n")
    put("/proc/cmdline", "BOOT_IMAGE=/vmlinuz quiet splash\n")
    put("/etc/os-release", OS_RELEASE[family])
    put("/etc/fstab", "UUID=x / ext4 defaults 0 1\n")
    put("/etc/environment", "PATH=/usr/bin\n")
    put("/etc/group", "root:x:0:\nvideo:x:44:\nsomebody:x:1000:\n")
    put("/etc/default/grub", 'GRUB_DEFAULT=0\nGRUB_CMDLINE_LINUX_DEFAULT="quiet splash"\nGRUB_CMDLINE_LINUX=""\n')
    folder("/etc/default/grub.d")
    put("/etc/grub.d/10_linux", "GRUB_TOP_LEVEL\n")
    put(f"/lib/modules/{kernel}/modules.dep", "x\n")
    put(f"/lib/modules/{kernel}/build/Makefile")
    put(f"/boot/vmlinuz-{kernel}")
    if family == "debian":
        put(f"/boot/initrd.img-{kernel}")
        put("/etc/initramfs-tools/modules", "# List of modules\n")
    elif family == "fedora":
        put(f"/boot/initramfs-{kernel}.img")
    else:
        put("/boot/vmlinuz-linux-surface")
        put("/boot/initramfs-linux-surface.img")
        put("/etc/mkinitcpio.conf", "MODULES=()\nHOOKS=(base systemd autodetect modconf kms keyboard block "
                                    "filesystems fsck)\n")
    put("/sys/power/mem_sleep", "[s2idle] deep\n")
    put("/sys/power/state", "freeze mem disk\n")
    put("/sys/power/disk", "[platform] shutdown reboot\n")
    put("/sys/class/rtc/rtc0/wakealarm")
    put("/sys/class/rtc/rtc0/since_epoch", "1797900000\n")
    put("/sys/kernel/security/lockdown", ("none [integrity] confidentiality" if secure_boot
                                          else "[none] integrity confidentiality") + "\n")
    put("/sys/firmware/acpi/platform_profile", "balanced\n")
    put("/sys/firmware/acpi/platform_profile_choices", "low-power balanced balanced-performance performance\n")
    put("/sys/class/backlight/intel_backlight/brightness", "500\n")
    put("/sys/class/backlight/intel_backlight/max_brightness", "1000\n")
    for name, kind, online in (("ADP1", "Mains", "1"), ("ACAD", "Mains", "1"), ("BAT1", "Battery", "")):
        put(f"/sys/class/power_supply/{name}/type", kind + "\n")
        if online:
            put(f"/sys/class/power_supply/{name}/online", online + "\n")
    put("/sys/class/watchdog/watchdog0/identity", "iTCO_wdt\n")
    put("/proc/asound/card0/id", "PCH\n")
    put("/proc/asound/cards", " 0 [PCH            ]: HDA-Intel - HDA Intel PCH\n")
    put("/proc/asound/card0/codec#0", "Codec: Realtek ALC274\n")
    # input, keyboard, lid, USB, network, camera and audio hardware
    put("/proc/bus/input/devices",
        'I: Bus=0003 Vendor=045e Product=09ae Version=0100\nN: Name="Microsoft Surface 045E:09AE Touchpad"\n\n'
        'I: Bus=0018 Vendor=045e Product=0a54 Version=0100\nN: Name="IPTS 045E:0A54 Touchscreen"\n\n'
        'I: Bus=0018 Vendor=045e Product=0a55\nN: Name="IPTS 045E:0A54 Stylus"\n')
    put("/proc/acpi/wakeup", "Device\tS-state\t  Status   Sysfs node\nXHC\t  S3\t*enabled   pci:0000:00:14.0\n")
    folder("/sys/bus/serial/drivers/surface_serial_hub")
    put("/sys/bus/serial/drivers/surface_serial_hub/serial0-0/power/wakeup", "enabled\n")
    put("/sys/bus/serial/devices/serial0-0/power/wakeup", "disabled\n")
    (root / "sys/bus/serial/devices/serial0-0/driver").symlink_to(root / "sys/bus/serial/drivers/surface_serial_hub")
    for name, value in (("1-7:1.0/bInterfaceClass", "03"), ("1-7:1.0/bInterfaceProtocol", "01"), ("1-7/idVendor", "045e"),
                        ("1-7/idProduct", "0922"), ("1-7/removable", "fixed"), ("1-7/power/wakeup", "disabled")):
        put(f"/sys/bus/usb/devices/{name}", value + "\n")
    put("/sys/class/net/wlp1s0/device/vendor", "0x11ab\n")
    put("/sys/class/net/wlp1s0/device/device", "0x2b38\n")
    put("/sys/class/net/wwan0/cdc_ncm/rx_max", "16384\n")
    put("/sys/class/video4linux/video0/name", "Surface camera\n")
    put("/sys/bus/iio/devices/iio:device0/name", "accel_3d\n")
    put("/sys/bus/pci/devices/0000:00:14.3/vendor", "0x8086\n")
    folder("/etc/NetworkManager/conf.d")
    put("/etc/modprobe.d/zz-blacklist.conf", "blacklist surface_platform_profile\n")
    if "Book" in model or "Studio" in model:
        gpu = "/sys/bus/pci/devices/0000:02:00.0"
        for name, value in (("vendor", "0x10de"), ("class", "0x030200"), ("power_state", "D0"), ("power/control", "auto"),
                            ("device", "0x1c8d" if model in ("Surface Book", "Surface Book 2") else "0x1f99"),
                            ("power/runtime_status", "suspended")):
            put(f"{gpu}/{name}", value + "\n")
        folder("/sys/module/nvidia")
    # software
    put("/usr/bin/powerprofilesctl", "x")
    put("/usr/lib/bluetooth/bluetoothd", "x")
    put("/usr/lib/firefox/firefox", "x")
    put("/boot/efi/EFI/Microsoft/Boot/bootmgfw.efi", "x")
    put("/usr/share/applications/steam.desktop", "[Desktop Entry]\nExec=steam\n")
    put("/etc/apt/sources.list.d/steam.list" if family == "debian"
        else "/var/lib/flatpak/app/com.valvesoftware.Steam/current", "x")
    for unit in ("nvidia-persistenced", "nvidia-suspend", "nvidia-hibernate", "nvidia-resume", "surface-dtx-daemon"):
        put(f"/usr/lib/systemd/system/{unit}.service", "[Unit]\n")
    put("/etc/surface-dtx/surface-dtx-daemon.conf", '[handler.detach]\nexec = "./detach.sh"\n')
    put("/etc/surface-dtx/detach.sh", "#!/bin/sh\n")


class Machine:
    """What the pretend commands have done so far. `run` stands in for sysfs.run."""

    def __init__(self, root: Path, family: str, secure_boot: bool = False):
        self.root, self.family, self.secure_boot = root, family, secure_boot
        self.packages = {"linux-image-surface", "iptsd", "linux-surface-secureboot-mok", "kernel-surface",
                         "linux-surface", "linux-firmware"}
        self.units = {"iptsd@.service": "static", "systemd-zram-setup@zram0.service": "disabled",
                      "nvidia-persistenced.service": "enabled", "thermald.service": "enabled"}
        self.active: set[str] = set()
        self.settings: dict = {}
        self.msr = 0x1e0                                    # CPU current limit: 60 A, not locked

    def read(self, path, default: str = "") -> str:
        f = self.root / str(path).lstrip("/")
        return f.read_text() if f.exists() else default

    def write(self, path, text: str) -> None:
        f = self.root / str(path).lstrip("/")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)

    def run(self, argv, timeout=10, **kw) -> subprocess.CompletedProcess:
        argv = [str(a) for a in argv]
        name, args = os.path.basename(argv[0]), argv[1:]
        out, code = self._command(name, argv, args)
        return subprocess.CompletedProcess(argv, code, out, "")

    def _command(self, name, argv, args) -> tuple[str, int]:
        joined = " ".join(args)
        if argv[0].endswith("pl4-apply"):                   # the script that fix installs
            conf = self.read("/etc/surface-companion/pl4.conf")
            watts = int(conf.split("WATTS=")[-1].split()[0]) if "WATTS=" in conf else 30
            self.msr = (self.msr & ~0x1FFF) | watts * 8
        elif name == "rdmsr":
            return f"{self.msr:x}\n", 0
        elif name == "wrmsr":
            self.msr = int(args[-1], 16)
        elif name == "sh" and "command -v" in joined:
            return "/usr/bin/" + args[-1].split()[-1] + "\n", 0
        elif name == "which":
            return "/usr/bin/" + args[-1] + "\n", 0
        elif name == "systemctl":
            return self._systemctl(args)
        elif name == "pacman" and args and args[0].startswith("-Q"):
            return (f"{args[-1]} 1.0-1\n", 0) if args[-1] in self.packages else ("", 1)
        elif name in ("apt-get", "dnf", "pacman", "zypper"):
            self._packages(name, args)
        elif name == "apt-cache":
            return args[-1] + ":\n  Installed: (none)\n  Candidate: 3.0\n", 0
        elif name == "dpkg-query":
            return ("install ok installed|1.0", 0) if args[-1] in self.packages else ("", 1)
        elif name == "rpm":
            return ("1.0-1\n", 0) if args[-1] in self.packages else ("", 1)
        elif name == "modprobe":
            self._modprobe(args)
        elif name == "modinfo":
            module = args[-1].replace("-", "_")
            known = module in ("v4l2loopback", "nvidia", "zram") or module.startswith(
                ("surface", "pinctrl", "intel_lpss", "8250", "hid", "xhci", "nvme"))
            if "name" in args:
                return (module + "\n", 0) if known else ("", 1)
            return (f"filename: /lib/modules/{module}.ko\n", 0) if known else ("", 1)
        elif name == "gsettings":
            if args[0] == "get":
                return self.settings.get((args[1], args[2]), "'nothing'") + "\n", 0
            if args[0] == "set":
                self.settings[(args[1], args[2])] = f"'{args[3]}'"
        elif name in ("kwriteconfig6", "kreadconfig6"):
            opts = {args[i][2:]: args[i + 1] for i in range(len(args) - 1) if args[i] in ("--file", "--group", "--key")}
            key = tuple(opts.get(k, "") for k in ("file", "group", "key"))
            if name == "kreadconfig6":
                return self.settings.get(key, "") + "\n", 0
            if "--delete" in args:
                self.settings.pop(key, None)
            else:
                self.settings[key] = args[-1]
        elif name == "mokutil":
            if "--sb-state" in args:
                return ("SecureBoot enabled\n" if self.secure_boot else "SecureBoot disabled\n"), 0
            if any(a.startswith("--generate-hash") for a in args):
                return "$6$pretend\n", 0
            if "--test-key" in args:
                return "is not enrolled\n", 0
        elif name == "openssl" and "-keyout" in args:
            self.write(args[args.index("-keyout") + 1], "key")
            self.write(args[args.index("-out") + 1], "cert")
        elif name == "loginctl":
            if "list-sessions" in args:
                return "1 1000 somebody seat0 tty2\n", 0
            if "show-session" in args:
                return "Name=somebody\nType=wayland\nClass=user\nActive=yes\nRemote=no\nState=active\nSeat=seat0\n", 0
        elif name in ("usermod", "gpasswd"):
            self._group("video", args[-1], remove=name == "gpasswd" and "-d" in args,
                        who=args[args.index("-d") + 1] if "-d" in args else args[-1])
        elif name == "amixer":
            if "sset" in args or "set" in args:
                self.settings[("amixer",)] = args[-1]
            now = self.settings.get(("amixer",), "Enabled")
            return ("Simple mixer control 'Auto-Mute Mode',0\n  Capabilities: enum\n  Items: 'Disabled' 'Enabled'\n"
                    f"  Item0: '{now}'\n"), 0
        elif name == "sysctl":
            self._sysctl(args)
        elif name == "cam":
            return ("Available cameras:\n1: Internal front camera (\\_SB_.PCI0.I2C2.CAMF)\n"
                    "2: Internal back camera (\\_SB_.PCI0.I2C3.CAMR)\n"), 0
        elif name == "iptsd":
            return "iptsd 3.0.0\n", 0
        elif name == "journalctl" and "bluetooth" in args:
            return "profiles/sap/server.c:sap_server_register() Sap driver initialization failed.\n", 0
        elif name in ("fallocate", "dd"):
            self.write(args[-1] if name == "fallocate" else next(a[3:] for a in args if a.startswith("of=")), "")
        elif name == "btrfs" and "mkswapfile" in args:
            self.write(args[-1], "")
        elif name == "swapon" and args and args[-1].startswith("/"):
            self.write("/proc/swaps", f"Filename Type Size Used Priority\n{args[-1]} file 8000000 0 -2\n")
        elif name == "swapoff":
            self.write("/proc/swaps", "Filename Type Size Used Priority\n")
        elif name == "findmnt":
            if "FSTYPE" in joined:
                return "ext4 abcd-1234\n", 0
            return ("/dev/nvme0n1p2\n" if "SOURCE" in joined else "abcd-1234\n"), 0
        elif name == "df":
            return "  Avail\n 200000000000\n", 0
        elif name == "filefrag":
            return (" ext:     logical_offset:        physical_offset: length:   expected: flags:\n"
                    "   0:        0..       0:      34816..     34816:      1:\n"), 0
        elif name == "timedatectl":
            if "set-local-rtc" in args:
                self.settings[("rtc",)] = args[-1]
            return ("yes\n" if self.settings.get(("rtc",)) == "1" else "no\n"), 0
        elif name == "flatpak":
            self._flatpak(args)
            return ("com.valvesoftware.Steam\n" if "list" in args else ""), 0
        elif name == "lspci":
            return "00:02.0 VGA compatible controller: Intel\n", 0
        elif name in ("grubby", "kernelstub"):
            return self._boot_args(name, args), 0
        return "", 0

    def _systemctl(self, args) -> tuple[str, int]:
        words = [a for a in args if not a.startswith("-")]
        verb, units = (words[0] if words else ""), words[1:]
        now = "--now" in args
        for unit in units:
            if verb == "enable":
                self.units[unit] = "enabled"
                if now:
                    self.active.add(unit)
            elif verb == "disable":
                self.units[unit] = "disabled"
                if now:
                    self.active.discard(unit)
            elif verb == "mask":
                self.units[unit] = "masked"
                self.active.discard(unit)
            elif verb == "unmask" and self.units.get(unit) == "masked":
                self.units[unit] = "disabled"
            elif verb in ("start", "restart"):
                self.active.add(unit)
            elif verb == "stop":
                self.active.discard(unit)
        if verb == "is-enabled" and units:
            state = self.units.get(units[0], "not-found")
            return state + "\n", 0 if state in ("enabled", "static") else 1
        if verb == "is-active" and units:
            return ("active\n", 0) if units[0] in self.active else ("inactive\n", 3)
        return "", 0

    def _packages(self, name, args) -> None:
        words = {a for a in args if not a.startswith("-")}
        if "install" in words or (name == "pacman" and any(a.startswith("-S") for a in args)):
            self.packages |= words - {"install"}
            if "linux-firmware" in self.packages or "intel-vsc-firmware" in self.packages:
                self.write("/lib/firmware/intel/ipu3-fw.bin", "firmware")
        elif words & {"remove", "purge"} or (name == "pacman" and any(a.startswith("-R") for a in args)):
            self.packages -= words

    def _modprobe(self, args) -> None:
        modules = [a.replace("-", "_") for a in args if not a.startswith("-") and "=" not in a]
        if not modules:
            return
        if "-r" in args or "--remove" in args:
            for module in modules:
                shutil.rmtree(self.root / "sys/module" / module, ignore_errors=True)
                kept = [x for x in self.read("/proc/modules").splitlines(True) if not x.startswith(module + " ")]
                self.write("/proc/modules", "".join(kept))
            return
        module = modules[0]
        (self.root / "sys/module" / module).mkdir(parents=True, exist_ok=True)
        self.write("/proc/modules", self.read("/proc/modules") + module + " 1 0 - Live 0x0\n")

    def _sysctl(self, args) -> None:
        def apply(line):
            key, value = line.split("=", 1)
            self.write("/proc/sys/" + key.strip().replace(".", "/"), value.strip() + "\n")
        for a in args:
            if "=" in a:
                apply(a)
            elif a == "--system":
                for conf in sorted((self.root / "etc/sysctl.d").glob("*.conf")):
                    for line in conf.read_text().splitlines():
                        if "=" in line and not line.startswith("#"):
                            apply(line)

    def _group(self, group: str, _unused: str, remove: bool, who: str) -> None:
        lines = []
        for line in self.read("/etc/group").splitlines():
            fields = line.split(":")
            if fields[0] == group:
                members = [m for m in fields[3].split(",") if m and m != who]
                if not remove:
                    members.append(who)
                fields[3] = ",".join(members)
            lines.append(":".join(fields))
        self.write("/etc/group", "\n".join(lines) + "\n")

    def _flatpak(self, args) -> None:
        if "override" not in args:
            return
        conf = "/var/lib/flatpak/overrides/com.valvesoftware.Steam"
        lines = [x for x in self.read(conf).splitlines() if x and x != "[Environment]"]
        for a in args:
            if a.startswith("--env="):
                lines = [x for x in lines if x.split("=")[0] != a[6:].split("=")[0]] + [a[6:]]
            elif a.startswith("--unset-env="):
                lines = [x for x in lines if x.split("=")[0] != a[12:]]
        if lines:
            self.write(conf, "[Environment]\n" + "\n".join(lines) + "\n")
        else:
            (self.root / conf.lstrip("/")).unlink(missing_ok=True)

    def _boot_args(self, name, args) -> str:
        """grubby (Fedora) and kernelstub (Pop!_OS): kernel arguments kept by the tool itself."""
        held = self.settings.setdefault(("boot",), [])
        for i, a in enumerate(args):
            if a.startswith("--args="):
                held += [x for x in a[7:].strip('"').split() if x not in held]
            elif a.startswith("--remove-args="):
                held[:] = [x for x in held if x not in a[14:].strip('"').split()]
            elif name == "kernelstub" and a == "-a":
                held.append(args[i + 1])
            elif name == "kernelstub" and a == "-d" and args[i + 1] in held:
                held.remove(args[i + 1])
        if not held:
            self.settings.pop(("boot",))
        # the real format: one quoted args= line for each boot entry, newest arguments last
        return 'index=0\nkernel="/boot/vmlinuz"\nargs="' + " ".join(["ro", *held]) + '"\nroot="UUID=abcd-1234"\n'


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(f.relative_to(root)): f.read_bytes() for f in root.rglob("*") if f.is_file() and not f.is_symlink()}


def differences(before: dict, after: dict) -> list[str]:
    """What an undo left different. Loaded kernel modules stay until a restart, a firmware package stays installed,
    and a /sys or /proc value reads the same with or without its newline."""
    out = []
    for path in sorted(set(before) | set(after)):
        if path.startswith("sys/module/") or path == "proc/modules" or "ipu3-fw" in path:
            continue
        a, b = before.get(path), after.get(path)
        if a == b or (path.startswith(("sys/", "proc/")) and a is not None and b is not None and a.strip() == b.strip()):
            continue
        out.append(f"/{path}: {'created' if a is None else 'removed' if b is None else 'changed'}")
    return out
