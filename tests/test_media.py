"""Writing an installer ISO to a USB stick. The point of most of these is what must be REFUSED."""
import hashlib
import json
import os
import subprocess

import pytest

from surface_companion import actions, sysfs
from surface_companion.pkg import media

GiB = 1024 ** 3


def make_iso(tmp_path, size=3 * 1024 * 1024, name="inst.iso", magic=True):
    data = bytearray(os.urandom(size))
    if magic:
        data[0x8001:0x8006] = b"CD001"
    p = tmp_path / name
    p.write_bytes(bytes(data))
    return p, hashlib.sha256(bytes(data)).hexdigest()


def disk(name="sdb", tran="usb", size=8 * GiB, mounts=(), children=(), ro=False, typ="disk", model="Cruzer", vendor="SanDisk"):
    return {"name": name, "path": f"/dev/{name}", "size": size, "rm": True, "tran": tran, "type": typ, "model": model,
            "vendor": vendor, "ro": ro, "mountpoints": list(mounts) or [None], "children": list(children)}


def part(name, mounts=()):
    return {"name": name, "path": f"/dev/{name}", "size": GiB, "type": "part", "mountpoints": list(mounts) or [None]}


STICK = disk("sdb")
NVME = disk("nvme0n1", tran="nvme", size=512 * GiB, children=[part("nvme0n1p1", ["/boot/efi"]), part("nvme0n1p2", ["/"])])
NODES = [NVME, STICK, disk("sdc", children=[part("sdc1", ["/home"])]), disk("sdd", ro=True), disk("loop0", tran=None, typ="loop")]


class Dev:
    """A temp file standing in for the block device; records every attempt to open one."""
    def __init__(self, monkeypatch, tmp_path):
        self.file = tmp_path / "fake-device"
        self.file.write_bytes(b"\0" * (4 * 1024 * 1024))
        self.opened, self.runs = [], []
        monkeypatch.setattr(media, "_open_device", self._open)
        monkeypatch.setattr(media, "_open_device_ro", lambda p: os.open(self.file, os.O_RDONLY))
        monkeypatch.setattr(sysfs, "run", self._run)

    def _open(self, path):
        self.opened.append(path)
        return os.open(self.file, os.O_WRONLY)

    def _run(self, argv, timeout=10, **kw):
        self.runs.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")


# ---------------------------------------------------------------- which drives may be written

def test_only_usb_disks_are_listed_and_only_clean_ones_are_eligible():
    drives = {d["path"]: d for d in media.usb_drives(NODES)}
    assert set(drives) == {"/dev/sdb", "/dev/sdc", "/dev/sdd"}                    # not nvme, not loop
    assert drives["/dev/sdb"]["eligible"] and drives["/dev/sdb"]["name"] == "SanDisk Cruzer"
    assert not drives["/dev/sdc"]["eligible"] and "in use by the system (/home)" in drives["/dev/sdc"]["reasons"][0]
    assert not drives["/dev/sdd"]["eligible"] and drives["/dev/sdd"]["reasons"] == ["read-only"]


@pytest.mark.parametrize("mount", ["/", "/boot", "/boot/efi", "/home", "/usr", "/var", "/etc", "/boot/grub", "/var/lib/x", "[SWAP]"])
def test_a_disk_with_a_system_mount_or_swap_is_never_eligible(mount):
    d = media.describe(disk(children=[part("sdb1", [mount])]))
    assert not d["eligible"] and "in use by the system" in d["reasons"][0]


def test_a_stick_mounted_in_the_usual_place_is_allowed_and_reports_the_mount():
    d = media.describe(disk(children=[part("sdb1", ["/run/media/me/STICK"])]))
    assert d["eligible"] and d["mounts"] == ["/run/media/me/STICK"]


def test_odd_sizes_and_partitions_are_not_eligible():
    assert not media.describe(disk(size=0))["eligible"]
    assert not media.describe(disk(size=4096 * GiB))["eligible"]
    assert "not a whole disk" in media.describe(disk(typ="part"))["reasons"]


def test_lsblk_falls_back_to_the_older_column_name(monkeypatch):
    calls = []

    def run(argv, timeout=10, **kw):
        calls.append(argv[-1])
        if argv[-1].endswith(",MOUNTPOINTS"):
            return subprocess.CompletedProcess(argv, 1, "", "unknown column")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"blockdevices": [dict(STICK, mountpoint=None)]}), "")
    monkeypatch.setattr(sysfs, "run", run)
    assert [d["path"] for d in media.usb_drives()] == ["/dev/sdb"] and calls[-1].endswith(",MOUNTPOINT")


# ---------------------------------------------------------------- refusals: nothing may be written

@pytest.mark.parametrize("device,confirm,why", [
    ("/dev/sdb", "/dev/sdc", "confirmation doesn't match"),
    ("/dev/sdb", "", "confirmation doesn't match"),
    ("/dev/nvme0n1", "/dev/nvme0n1", "not a USB drive"),                              # the internal disk, even if confirmed
    ("/dev/nvme0n1p2", "/dev/nvme0n1p2", "not a drive this app can see"),
    ("/dev/sdc", "/dev/sdc", "in use by the system"),
    ("/dev/sdd", "/dev/sdd", "read-only"),
    ("/dev/loop0", "/dev/loop0", "not a USB drive"),
    ("/dev/sde", "/dev/sde", "not a drive this app can see"),
    ("/dev/sdb1", "/dev/sdb1", "not a drive this app can see"),
])
def test_refused_targets_are_never_opened(monkeypatch, tmp_path, device, confirm, why):
    dev = Dev(monkeypatch, tmp_path)
    iso, _ = make_iso(tmp_path)
    with pytest.raises(media.MediaError, match=why):
        media.write_iso(str(iso), device, confirm, lambda l: None, nodes=NODES)
    assert dev.opened == [] and dev.file.read_bytes() == b"\0" * (4 * 1024 * 1024)


def test_a_file_that_is_not_an_iso_is_refused(monkeypatch, tmp_path):
    dev = Dev(monkeypatch, tmp_path)
    for p, why in ((make_iso(tmp_path, magic=False)[0], "isn't an ISO 9660"),
                   (tmp_path / "missing.iso", "is not a file"),
                   (make_iso(tmp_path, size=1000, name="tiny.iso")[0], "too small")):
        with pytest.raises(media.MediaError, match=why):
            media.write_iso(str(p), "/dev/sdb", "/dev/sdb", lambda l: None, nodes=NODES)
    for special in ("/etc/shadow", "/dev/zero", "/proc/kcore"):
        with pytest.raises(media.MediaError):
            media.write_iso(special, "/dev/sdb", "/dev/sdb", lambda l: None, nodes=NODES)
    assert dev.opened == []


def test_an_image_bigger_than_the_drive_is_refused(monkeypatch, tmp_path):
    dev = Dev(monkeypatch, tmp_path)
    iso, _ = make_iso(tmp_path, size=3 * 1024 * 1024)
    small = [disk("sdb", size=2 * 1024 * 1024)]
    with pytest.raises(media.MediaError, match="larger than the drive"):
        media.write_iso(str(iso), "/dev/sdb", "/dev/sdb", lambda l: None, nodes=small)
    assert dev.opened == []


def test_a_wrong_checksum_is_refused_before_anything_is_touched(monkeypatch, tmp_path):
    dev = Dev(monkeypatch, tmp_path)
    iso, _ = make_iso(tmp_path)
    with pytest.raises(media.MediaError, match="checksum does not match"):
        media.write_iso(str(iso), "/dev/sdb", "/dev/sdb", lambda l: None, nodes=NODES, expected_sha256="ab" * 32)
    assert dev.opened == [] and not any(c[0] == "umount" for c in dev.runs)


def test_failing_to_unmount_stops_before_writing(monkeypatch, tmp_path):
    dev = Dev(monkeypatch, tmp_path)
    iso, _ = make_iso(tmp_path)
    nodes = [disk("sdb", children=[part("sdb1", ["/run/media/me/STICK"])])]
    with pytest.raises(media.MediaError, match="Could not unmount"):
        media.write_iso(str(iso), "/dev/sdb", "/dev/sdb", lambda l: None, nodes=nodes,
                        unmount=lambda m: subprocess.CompletedProcess([], 1))
    assert dev.opened == []


def test_a_device_that_cannot_be_opened_exclusively_is_reported(monkeypatch, tmp_path):
    iso, _ = make_iso(tmp_path)

    def busy(path):
        raise OSError(16, "Device or resource busy")
    monkeypatch.setattr(media, "_open_device", busy)
    monkeypatch.setattr(sysfs, "run", lambda argv, timeout=10, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    with pytest.raises(media.MediaError, match="exclusively.*busy.*Nothing was written"):
        media.write_iso(str(iso), "/dev/sdb", "/dev/sdb", lambda l: None, nodes=NODES)


def test_the_real_open_is_exclusive():
    import inspect
    assert "O_EXCL" in inspect.getsource(media._open_device) and "O_WRONLY" in inspect.getsource(media._open_device)


# ---------------------------------------------------------------- a good write

def test_write_unmounts_writes_everything_verifies_and_rereads_partitions(monkeypatch, tmp_path):
    dev = Dev(monkeypatch, tmp_path)
    iso, digest = make_iso(tmp_path)
    nodes = [disk("sdb", children=[part("sdb1", ["/run/media/me/STICK"])])]
    unmounted, logs = [], []
    r = media.write_iso(str(iso), "/dev/sdb", "/dev/sdb", logs.append, nodes=nodes, unmount=lambda m: unmounted.append(m))
    assert unmounted == ["/run/media/me/STICK"] and dev.opened == ["/dev/sdb"]
    assert dev.file.read_bytes()[:iso.stat().st_size] == iso.read_bytes()
    assert r == {"device": "/dev/sdb", "bytes": iso.stat().st_size, "sha256": digest}
    assert ["sync"] in dev.runs and ["blockdev", "--rereadpt", "/dev/sdb"] in dev.runs
    assert "100%" in logs and any("verified" in l for l in logs) and any(l == f"image sha256: {digest}" for l in logs)


def test_a_matching_checksum_is_accepted_in_either_case(monkeypatch, tmp_path):
    Dev(monkeypatch, tmp_path)
    iso, digest = make_iso(tmp_path)
    media.write_iso(str(iso), "/dev/sdb", "/dev/sdb", lambda l: None, nodes=NODES, expected_sha256=" " + digest.upper() + " ")


def test_a_bad_read_back_is_reported(monkeypatch, tmp_path):
    dev = Dev(monkeypatch, tmp_path)
    iso, _ = make_iso(tmp_path)
    other = tmp_path / "other"
    other.write_bytes(os.urandom(4 * 1024 * 1024))
    monkeypatch.setattr(media, "_open_device_ro", lambda p: os.open(other, os.O_RDONLY))
    with pytest.raises(media.MediaError, match="read back from the drive does not match"):
        media.write_iso(str(iso), "/dev/sdb", "/dev/sdb", lambda l: None, nodes=NODES)


# ---------------------------------------------------------------- the service actions

def test_actions_are_admin_jobs_and_validate_their_arguments(monkeypatch, tmp_path):
    a = actions.build(actions.Settings(path=tmp_path / "s.json"))
    assert a["write_installer"].polkit == actions.POLKIT_ADMIN and a["write_installer"].job
    assert a["list_usb_drives"].polkit == actions.POLKIT_READ and not a["list_usb_drives"].job
    for bad in ({}, {"iso": "x", "device": "/dev/sdb"}, {"iso": 1, "device": "d", "confirm": "d"},
                {"iso": "x", "device": "d", "confirm": "d", "sha256": "xyz"}, {"iso": "x", "device": "d", "confirm": "d", "sha256": 5}):
        with pytest.raises(ValueError):
            a["write_installer"].fn(bad, lambda l: None)
    seen = []
    monkeypatch.setattr(media, "write_iso", lambda *x, **k: seen.append((x[:3], k)) or {"device": "/dev/sdb"})
    out = a["write_installer"].fn({"iso": "/i.iso", "device": "/dev/sdb", "confirm": "/dev/sdb", "sha256": ""}, lambda l: None)
    assert seen == [(("/i.iso", "/dev/sdb", "/dev/sdb"), {"expected_sha256": None})] and "Written to /dev/sdb" in out

    def refuse(*x, **k):
        raise media.MediaError("Nothing was written.")
    monkeypatch.setattr(media, "write_iso", refuse)
    with pytest.raises(RuntimeError, match="Nothing was written"):
        a["write_installer"].fn({"iso": "/i.iso", "device": "/dev/nvme0n1", "confirm": "/dev/nvme0n1"}, lambda l: None)
    monkeypatch.setattr(media, "_lsblk", lambda: NODES)
    assert [d["path"] for d in a["list_usb_drives"].fn({})] == ["/dev/sdb", "/dev/sdc", "/dev/sdd"]


# ---------------------------------------------------------------- the Software page card

def test_software_page_card_offers_only_eligible_sticks_and_needs_a_typed_confirmation(root, monkeypatch, tmp_path):
    from surface_companion.ui import pages
    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    page = w.pages["software"]
    page._app = app
    w.set_advanced(True)
    toasts, jobs = [], []
    monkeypatch.setattr(page.win, "toast", toasts.append)
    monkeypatch.setattr(page.win, "run_job", lambda title, action, args, done=None: jobs.append((title, action, args, done)))
    page._got_usb(media.usb_drives(NODES))
    assert page.usb_drive.count() == 1 and "/dev/sdb" in page.usb_drive.itemText(0)
    assert not page.usb_hidden.isHidden() and "/dev/sdc (in use by the system" in page.usb_hidden.text()
    assert "/dev/nvme0n1" not in page.usb_hidden.text() and not page.usb_write.isEnabled()          # needs an image too
    monkeypatch.setattr(pages.QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("/home/me/inst.iso", "")))
    page.pick_iso()
    assert page.usb_write.isEnabled() and page.usb_iso_label.text() == "inst.iso"
    page.usb_sha.setText("  ABC123 ")
    monkeypatch.setattr(pages.QInputDialog, "getText", staticmethod(lambda *a, **k: ("/dev/sdc", True)))     # wrong drive typed
    page.write_usb()
    assert jobs == [] and toasts[-1].startswith("That wasn't the drive name")
    monkeypatch.setattr(pages.QInputDialog, "getText", staticmethod(lambda *a, **k: ("", False)))           # cancelled
    page.write_usb()
    assert jobs == []
    monkeypatch.setattr(pages.QInputDialog, "getText", staticmethod(lambda *a, **k: (" /dev/sdb ", True)))
    page.write_usb()
    title, action, args, _ = jobs[0]
    assert (title, action) == ("Writing the installer", "write_installer")
    assert args == {"iso": "/home/me/inst.iso", "device": "/dev/sdb", "confirm": "/dev/sdb", "sha256": "abc123"}
    page._got_usb([])                                                                                      # nothing plugged in
    assert page.usb_drive.currentData() is None and not page.usb_write.isEnabled()
    w.close()
