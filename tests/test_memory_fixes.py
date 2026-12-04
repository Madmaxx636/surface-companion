"""zram, overflow swap file and hibernation swap."""
import subprocess

import pytest

from conftest import put
from surface_companion import device, fixes, sysfs
from surface_companion.fixes import auto, bootloader, catalog, memory
from surface_companion.fixes.base import MARK, Ctx, is_managed
from surface_companion.pkg import distro as dist

GiB = memory.GiB


def ctx(family="debian", initramfs="initramfs-tools"):
    return Ctx(device.Device(vendor="Microsoft Corporation", model="Surface Laptop 3", family="laptop",
                             cpu_vendor="intel", is_surface=True),
               dist.Distro(id={"debian": "ubuntu"}.get(family, family), family=family, initramfs=initramfs))


def meminfo(root, gib):
    put(root, "/proc/meminfo", f"MemTotal:       {int(gib * 1024 * 1024)} kB\nMemFree: 1 kB\n")


SWAPS_HEAD = "Filename\tType\tSize\tUsed\tPriority\n"


class World:
    def __init__(self, monkeypatch, root, fs="ext4", free=100 * GiB, zram_mod=True, offset="34816",
                 swaps="", tools=("update-grub",)):
        self.calls, self.root = [], root
        put(root, "/proc/swaps", SWAPS_HEAD + swaps)
        monkeypatch.setattr(sysfs, "have", lambda c: c in tools)

        def run(argv, timeout=10, **kw):
            self.calls.append(list(argv))
            out = ""
            if argv[:3] == ["modinfo", "-F", "name"]:
                out = "zram\n" if zram_mod and argv[3] == "zram" else ""
            elif argv[0] == "findmnt":
                out = f"{fs} 1111-2222\n"
            elif argv[0] == "df":
                out = f"Avail\n{free}\n"
            elif argv[0] == "filefrag":
                out = f"Filesystem type is: ef53\n ext:     logical_offset:        physical_offset: length:\n   0:        0..   32767:      {offset}..     67583:  32768:\n"
            elif argv[:3] == ["btrfs", "inspect-internal", "map-swapfile"]:
                out = offset + "\n"
            elif argv[:2] == ["systemctl", "is-enabled"]:
                out = "disabled\n"
            return subprocess.CompletedProcess(argv, 0, out, "")
        monkeypatch.setattr(sysfs, "run", run)

        def sh(argv, log, timeout=300):
            self.calls.append(list(argv))
            if argv[0] == "fallocate" or argv[:3] == ["btrfs", "filesystem", "mkswapfile"] or argv[0] == "dd":
                path = argv[-1] if argv[0] != "dd" else argv[2][3:]
                put(root, path, "swap")
            if argv[0] == "swapon":
                put(root, "/proc/swaps", (root / "proc/swaps").read_text() + f"{argv[-1]}\tfile\t4194300\t0\t-2\n")
            if argv[0] == "swapoff":
                lines = (root / "proc/swaps").read_text().splitlines(True)
                (root / "proc/swaps").write_text("".join(l for l in lines if not l.startswith(argv[-1])))
        for mod in (memory, bootloader, catalog):
            monkeypatch.setattr(mod, "sh", sh)
        put(root, "/usr/lib/systemd/system-generators/zram-generator", "")


# ---------------------------------------------------------------- sizing

@pytest.mark.parametrize("gib,expr,size_gib", [
    (3.7, "ram", 3.7), (7.6, "ram", 7.6), (11.5, "ram / 2", 5.75), (15.3, "min(ram / 4, 8192)", 3.825),
    (31.2, "min(ram / 4, 8192)", 7.8), (62.5, "min(ram / 4, 8192)", 8),
])
def test_zram_tiers_follow_installed_memory(gib, expr, size_gib):
    t = memory.tier(int(gib * GiB))
    assert t["expr"] == expr and abs(t["bytes"] / GiB - size_gib) < 0.01


# ---------------------------------------------------------------- zram fix

def test_zram_is_recommended_and_applied_by_auto_apply_when_missing(root, monkeypatch):
    meminfo(root, 7.6)
    World(monkeypatch, root)
    r = {x["id"]: x for x in fixes.evaluate(ctx())}["zram-swap"]
    assert r["level"] == "recommended" and r["status"] == "available"
    assert "7.6 GiB" in r["note"] and "up to 8 GB" in r["note"] and "4 GiB /swapfile" in r["note"]
    assert "zram-swap" in {x["id"] for x, _ in auto.plan(fixes.evaluate(ctx()), auto.blank())}


def test_zram_apply_writes_config_sysctl_starts_it_and_adds_overflow_swap(root, monkeypatch):
    meminfo(root, 15.3)
    w = World(monkeypatch, root)
    put(root, "/etc/fstab", "UUID=1 / ext4 defaults 0 1\n")
    memory.zram_apply(ctx(), lambda l: None)
    conf = (root / "etc/systemd/zram-generator.conf").read_text()
    assert conf == MARK + "[zram0]\nzram-size = min(ram / 4, 8192)\ncompression-algorithm = zstd\nswap-priority = 100\n"
    assert (root / "etc/sysctl.d/99-surface-companion-zram.conf").read_text().endswith(
        "vm.swappiness = 180\nvm.page-cluster = 0\n")
    assert ["systemctl", "start", "systemd-zram-setup@zram0.service"] in w.calls
    assert ["fallocate", "-l", "2G", "/swapfile"] in w.calls and ["swapon", "--priority=-2", "/swapfile"] in w.calls
    assert (root / "etc/fstab").read_text() == \
        f"UUID=1 / ext4 defaults 0 1\n{MARK}/swapfile none swap defaults,pri=-2 0 0\n"
    assert not any(c[0] == "apt-get" for c in w.calls)                                  # generator already there
    assert memory.zram_detect(ctx()) == "applied"


def test_zram_installs_the_generator_per_family(root, monkeypatch):
    meminfo(root, 7.6)
    for family, argv in (("debian", ["apt-get", "install", "-y", "systemd-zram-generator"]),
                         ("fedora", ["dnf", "install", "-y", "zram-generator"]),
                         ("arch", ["pacman", "-S", "--needed", "--noconfirm", "zram-generator"])):
        w = World(monkeypatch, root, swaps="/dev/sda2 partition 8000000 0 -2\n")
        (root / "usr/lib/systemd/system-generators/zram-generator").unlink()
        for p in ("etc/systemd/zram-generator.conf", "etc/sysctl.d/99-surface-companion-zram.conf"):
            (root / p).unlink(missing_ok=True)
        memory.zram_apply(ctx(family), lambda l: None)
        assert [c for c in w.calls if c[0] in ("apt-get", "dnf", "pacman")] == [argv], family
        assert not any(c[0] == "fallocate" for c in w.calls)                            # disk swap already there


def test_existing_zram_of_any_origin_is_left_alone(root, monkeypatch):
    meminfo(root, 7.6)
    w = World(monkeypatch, root, swaps="/dev/zram0 partition 7981052 0 100\n")
    assert memory.zram_detect(ctx()) == "applied"
    memory.zram_apply(ctx(), lambda l: None)
    assert not (root / "etc/sysctl.d/99-surface-companion-zram.conf").exists()
    World(monkeypatch, root)
    put(root, "/etc/systemd/zram-generator.conf", "[zram0]\nzram-size = ram / 2\n")              # yours, not running
    assert memory.zram_detect(ctx()) == "applied"
    assert "already set up" in memory.zram_note(ctx())
    with pytest.raises(RuntimeError, match="didn't write"):
        memory.zram_revert(ctx(), lambda l: None)
    assert (root / "etc/systemd/zram-generator.conf").read_text() == "[zram0]\nzram-size = ram / 2\n"


def test_overflow_swap_is_skipped_on_btrfs_or_low_disk(root, monkeypatch):
    meminfo(root, 7.6)
    w = World(monkeypatch, root, fs="btrfs")
    logs = []
    memory.zram_apply(ctx(), logs.append)
    assert not any(c[0] in ("fallocate", "swapon") for c in w.calls) and any("btrfs" in l for l in logs)
    memory.zram_revert(ctx(), lambda l: None)
    w = World(monkeypatch, root, free=12 * GiB)
    logs = []
    memory.zram_apply(ctx(), logs.append)
    assert not any(c[0] == "fallocate" for c in w.calls) and any("10 GiB" in l for l in logs)


def test_zram_failure_rolls_back(root, monkeypatch):
    meminfo(root, 7.6)
    World(monkeypatch, root)

    def boom(argv, log, timeout=300):
        if argv[:2] == ["systemctl", "start"]:
            raise RuntimeError("systemctl failed (1)")
    monkeypatch.setattr(memory, "sh", boom)
    with pytest.raises(RuntimeError, match="systemctl failed"):
        memory.zram_apply(ctx(), lambda l: None)
    assert not (root / "etc/systemd/zram-generator.conf").exists()
    assert not (root / "etc/sysctl.d/99-surface-companion-zram.conf").exists()


def test_zram_revert_removes_everything_and_restores_kernel_defaults(root, monkeypatch):
    meminfo(root, 7.6)
    w = World(monkeypatch, root)
    put(root, "/etc/fstab", "UUID=1 / ext4 defaults 0 1\n")
    memory.zram_apply(ctx(), lambda l: None)
    w.calls.clear()
    memory.zram_revert(ctx(), lambda l: None)
    assert ["swapoff", "/swapfile"] in w.calls and not (root / "swapfile").exists()
    assert (root / "etc/fstab").read_text() == "UUID=1 / ext4 defaults 0 1\n"
    assert ["systemctl", "stop", "systemd-zram-setup@zram0.service"] in w.calls
    assert ["sysctl", "-w", "vm.swappiness=60", "vm.page-cluster=3"] in w.calls
    assert not is_managed(memory.ZRAM_CONF) and not (root / "etc/systemd/zram-generator.conf").exists()


def test_a_swapfile_you_made_is_never_removed(root, monkeypatch):
    meminfo(root, 7.6)
    World(monkeypatch, root, swaps="/swapfile file 2097148 0 -2\n")
    put(root, "/swapfile", "mine")
    put(root, "/etc/fstab", "/swapfile none swap sw 0 0\n")
    memory.zram_apply(ctx(), lambda l: None)
    memory.zram_revert(ctx(), lambda l: None)
    assert (root / "swapfile").read_text() == "mine" and (root / "etc/fstab").read_text() == "/swapfile none swap sw 0 0\n"


def test_zram_not_offered_without_the_module_or_on_unknown_distributions(root, monkeypatch):
    meminfo(root, 7.6)
    World(monkeypatch, root, zram_mod=False)
    assert "zram-swap" not in {x["id"] for x in fixes.evaluate(ctx())}
    World(monkeypatch, root)
    assert "zram-swap" not in {x["id"] for x in fixes.evaluate(ctx("suse"))}


# ---------------------------------------------------------------- hibernation

def grub(root):
    (root / "etc/default/grub.d").mkdir(parents=True, exist_ok=True)


def test_hibernate_is_optional_and_explains_lockdown(root, monkeypatch):
    meminfo(root, 7.6)
    grub(root)
    World(monkeypatch, root)
    put(root, "/sys/power/state", "freeze mem disk")
    put(root, "/sys/kernel/security/lockdown", "[none] integrity confidentiality")
    r = {x["id"]: x for x in fixes.evaluate(ctx())}["hibernate-swap"]
    assert r["level"] == "optional" and r["reboot"] and "8 GiB /swapfile-hibernate" in r["note"]
    assert "hibernate-swap" not in {x["id"] for x, _ in auto.plan(fixes.evaluate(ctx()), auto.blank())}
    put(root, "/sys/kernel/security/lockdown", "none [integrity] confidentiality")
    assert "lockdown" in memory.hibernate_note(ctx())
    with pytest.raises(RuntimeError, match="lockdown"):
        memory.hibernate_apply(ctx(), lambda l: None)


def test_hibernate_apply_creates_the_file_sets_resume_and_rebuilds_the_initramfs(root, monkeypatch):
    meminfo(root, 7.6)
    grub(root)
    w = World(monkeypatch, root)
    put(root, "/sys/power/state", "freeze mem disk")
    put(root, "/etc/fstab", "UUID=1 / ext4 defaults 0 1\n")
    memory.hibernate_apply(ctx(), lambda l: None)
    assert ["fallocate", "-l", "8G", "/swapfile-hibernate"] in w.calls
    assert ["swapon", "--priority=-3", "/swapfile-hibernate"] in w.calls
    grubcfg = (root / "etc/default/grub.d/50-surface-companion.cfg").read_text()
    assert "resume=UUID=1111-2222" in grubcfg and "resume_offset=34816" in grubcfg
    assert (root / "etc/initramfs-tools/conf.d/surface-companion-resume").read_text().endswith("RESUME=UUID=1111-2222\n")
    assert ["update-initramfs", "-u", "-k", "all"] in w.calls
    assert memory.hibernate_detect(ctx()) == "applied"                                      # before the restart too
    memory.hibernate_revert(ctx(), lambda l: None)
    assert not (root / "etc/default/grub.d/50-surface-companion.cfg").exists()
    assert not (root / "swapfile-hibernate").exists() and not (root / "etc/initramfs-tools/conf.d/surface-companion-resume").exists()
    assert (root / "etc/fstab").read_text() == "UUID=1 / ext4 defaults 0 1\n"


def test_hibernate_on_btrfs_and_dracut(root, monkeypatch):
    meminfo(root, 7.6)
    grub(root)
    w = World(monkeypatch, root, fs="btrfs", offset="198144")
    put(root, "/sys/power/state", "freeze mem disk")
    put(root, "/lib/modules/6.9-surface/modules.dep", "")
    put(root, "/boot/vmlinuz-6.9-surface", "")
    put(root, "/boot/initramfs-6.9-surface.img", "")
    c = ctx("fedora", "dracut")
    c.dev.kernel = "6.9-surface"
    memory.hibernate_apply(c, lambda l: None)
    assert ["btrfs", "filesystem", "mkswapfile", "--size", "8g", "/swapfile-hibernate"] in w.calls
    assert "resume_offset=198144" in (root / "etc/default/grub.d/50-surface-companion.cfg").read_text()
    assert 'add_dracutmodules+=" resume "' in (root / "etc/dracut.conf.d/50-surface-companion-resume.conf").read_text()


def test_hibernate_refuses_low_disk_and_rolls_back_on_failure(root, monkeypatch):
    meminfo(root, 7.6)
    grub(root)
    World(monkeypatch, root, free=12 * GiB)
    put(root, "/sys/power/state", "freeze mem disk")
    with pytest.raises(RuntimeError, match="Not enough free space"):
        memory.hibernate_apply(ctx(), lambda l: None)
    World(monkeypatch, root, offset="")                                                    # offset not found
    put(root, "/etc/fstab", "UUID=1 / ext4 defaults 0 1\n")
    with pytest.raises(RuntimeError, match="resume_offset"):
        memory.hibernate_apply(ctx(), lambda l: None)
    assert not (root / "swapfile-hibernate").exists() and (root / "etc/fstab").read_text() == "UUID=1 / ext4 defaults 0 1\n"


def test_mkinitcpio_without_a_resume_hook_is_explained_and_rolled_back(root, monkeypatch):
    meminfo(root, 7.6)
    grub(root)
    World(monkeypatch, root)
    put(root, "/sys/power/state", "freeze mem disk")
    put(root, "/etc/mkinitcpio.conf", "HOOKS=(base udev autodetect modconf block filesystems fsck)\n")
    with pytest.raises(RuntimeError, match="Add 'resume'"):
        memory.hibernate_apply(ctx("arch", "mkinitcpio"), lambda l: None)
    assert not (root / "etc/default/grub.d/50-surface-companion.cfg").exists() and not (root / "swapfile-hibernate").exists()


def test_an_existing_big_swap_with_resume_counts_as_applied(root, monkeypatch):
    meminfo(root, 7.6)
    World(monkeypatch, root, swaps="/dev/nvme0n1p3 partition 8388604 0 -2\n")
    put(root, "/proc/cmdline", "quiet resume=UUID=abcd")
    assert memory.hibernate_detect(ctx()) == "applied"
    put(root, "/proc/cmdline", "quiet")
    assert memory.hibernate_detect(ctx()) == "available"
