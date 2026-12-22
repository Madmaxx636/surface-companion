"""Turn a Kubuntu installer image into one that also installs the Surface kernel and this app.

The image is not rebuilt. Two small files are added to it:

- casper/zz-surface-setup.squashfs   casper stacks every *.squashfs in casper/ over the live system, so this replaces
                                     the installer's unpackfs.conf with one that also unpacks the payload;
- surface/payload.squashfs           copied onto the new system: the packages, the signing key and a first-login popup.

Packages are resolved against the image's own package list, so only what that release is missing is downloaded, and
apt checks every download against the Ubuntu and linux-surface signatures. Nothing here needs root.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Callable

from . import catalog, usbkit

Log = Callable[[str], None]
TOOLS = ("xorriso", "unsquashfs", "mksquashfs", "apt-get", "gpg")
RELEASES = {"26.04": "resolute"}
PACKAGES = ["linux-image-surface", "linux-headers-surface", "iptsd", "linux-surface-secureboot-mok"]
LAYER, PAYLOAD = "/casper/zz-surface-setup.squashfs", "/surface/payload.squashfs"


class MediaBuildError(Exception):
    pass


def _run(argv: list[str], **kw) -> subprocess.CompletedProcess:
    r = subprocess.run(argv, capture_output=True, **kw)
    if r.returncode:
        tail = (r.stderr or r.stdout or b"").decode(errors="replace").strip().splitlines()[-3:]
        raise MediaBuildError(f"{argv[0]} failed: " + " / ".join(tail))
    return r


def check_tools() -> None:
    missing = [t for t in TOOLS if not shutil.which(t)]
    if missing:
        raise MediaBuildError("Install these first: " + ", ".join(missing)
                              + " (packages xorriso, squashfs-tools, apt, gnupg).")


def release_of(disk_info: str) -> str:
    """The Ubuntu release from the image's .disk/info, for example "Kubuntu 26.04.1 LTS ..."."""
    if not disk_info.startswith("Kubuntu"):
        raise MediaBuildError("Only Kubuntu images are supported so far.")
    version = ".".join((disk_info.split() + [""])[1].split(".")[:2])
    named = re.search(r'"([A-Za-z]+) [A-Za-z]+"', disk_info)             # Kubuntu 26.04.1 LTS "Resolute Raccoon"
    if version in RELEASES:
        return RELEASES[version]
    try:
        newer = tuple(int(p) for p in version.split(".")) >= (26, 4)
    except ValueError:
        newer = False
    if named and newer:                                                  # a release newer than this app: the image names it
        return named.group(1).lower()
    raise MediaBuildError(f"Kubuntu {version} isn't supported (26.04 and newer are).")


def unpackfs_conf(original: str) -> str:
    """The installer's list of things to unpack, with the payload added."""
    if "unpack:" not in original:
        raise MediaBuildError("This image's installer isn't laid out as expected (unpackfs.conf).")
    return (original.rstrip("\n") + f'\n    -   source: "/cdrom{PAYLOAD}"\n        sourcefs: "squashfs"\n'
            '        destination: ""\n')


# ------------------------------------------------------------------ what goes onto the new system

SETUP_SH = r'''#!/bin/sh
# Runs as root, once, from the first-login popup.  Usage: setup.sh keep|off   (Secure Boot choice)
set -e
here=/opt/surface-setup
export DEBIAN_FRONTEND=noninteractive
install -Dm644 "$here/linux-surface.gpg" /usr/share/keyrings/linux-surface.gpg
echo "@APT_LINE@" > /etc/apt/sources.list.d/linux-surface.list
mode="$1"
set --
for f in "$here"/debs/*.deb; do
    case "$mode:${f##*/}" in off:linux-surface-secureboot-mok*) continue ;; esac
    set -- "$@" "$f"
done
apt-get -o DPkg::Lock::Timeout=900 install -y --no-install-recommends "$@"
# The one password was this run: don't ask that person again for changes made in the app.
if [ -n "$PKEXEC_UID" ]; then
    PYTHONPATH=/usr/lib/surface-companion python3 -m surface_companion.passwordless "$PKEXEC_UID"
fi
rm -f /etc/xdg/autostart/surface-setup.desktop
'''

POPUP_SH = r'''#!/bin/sh
# First login: offer to install the Surface kernel and app. One password prompt (pkexec), then nothing more.
here=/opt/surface-setup
title="Set up Surface"
kdialog --title "$title" --yesno "Install the Surface kernel, touch support and Surface Companion now?\n\nEverything is already on this computer. You'll be asked for your password once, and Surface Companion won't ask again (you can change that in the app)." || exit 0
mode=keep
if mokutil --sb-state 2>/dev/null | grep -qi "enabled"; then
    mode=$(kdialog --title "$title" --menu "Secure Boot is on. Choose how to handle it:" \
        keep "Keep it on (at the next restart, a blue screen asks to enrol a key; code: surface)" \
        off "I'll turn Secure Boot off in the UEFI settings") || exit 0
fi
kdialog --title "$title" --passivepopup "Installing. This takes a few minutes; you'll be told when it's done." 10 &
if ! out=$(pkexec "$here/setup.sh" "$mode" 2>&1); then
    printf '%s\n' "$out" > "$HOME/surface-setup.log"
    kdialog --title "$title" --error "Setup didn't finish. Details are in surface-setup.log in your home folder. This popup will come back at your next login."
    exit 1
fi
if [ "$mode" = keep ]; then
    note="At the blue screen after restarting: choose Enroll MOK, Continue, Yes, type surface, then Reboot."
else
    note="Now turn Secure Boot off: shut down, then hold Volume Up while pressing Power, and open Security."
fi
kdialog --title "$title" --yesno "Done.\n\n$note\n\nRestart now?" && systemctl reboot
'''

AUTOSTART = """[Desktop Entry]
Type=Application
Name=Set up Surface
Exec=/opt/surface-setup/popup.sh
OnlyShowIn=KDE;
X-KDE-autostart-after=panel
"""


def payload_tree(root: Path, debs: list[Path], keyring: bytes) -> None:
    here = root / "opt/surface-setup"
    (here / "debs").mkdir(parents=True)
    for d in debs:
        shutil.copy(d, here / "debs" / d.name)
    (here / "linux-surface.gpg").write_bytes(keyring)
    (here / "setup.sh").write_text(SETUP_SH.replace("@APT_LINE@", catalog.APT_LINE))
    (here / "popup.sh").write_text(POPUP_SH)
    auto = root / "etc/xdg/autostart"
    auto.mkdir(parents=True)
    (auto / "surface-setup.desktop").write_text(AUTOSTART)
    for p in [root, *root.rglob("*")]:            # these folders merge into the new system's /etc and /opt
        os.chmod(p, 0o755 if p.is_dir() or p.suffix == ".sh" else 0o644)


# ------------------------------------------------------------------ downloading

def surface_keyring(work: Path, opener=urllib.request.urlopen) -> bytes:
    with opener(catalog.KEY_URL, timeout=60) as r:
        armored = r.read()
    (work / "surface.asc").write_bytes(armored)
    shown = _run(["gpg", "--homedir", str(work), "--show-keys", "--with-colons", str(work / "surface.asc")]).stdout
    prints = [line.split(":")[9] for line in shown.decode().splitlines() if line.startswith("fpr:")]
    if not any(p.endswith(catalog.KEY_FPR_SUFFIX) for p in prints):
        raise MediaBuildError("The linux-surface signing key doesn't match its known fingerprint; stopping.")
    return _run(["gpg", "--homedir", str(work), "--dearmor"], input=armored).stdout


def download_packages(work: Path, codename: str, status: bytes, ubuntu_keys: bytes, keyring: bytes,
                      app_deb: Path, log: Log) -> list[Path]:
    """Everything PACKAGES and the app need that the image doesn't already have."""
    (work / "status").write_bytes(status)
    (work / "ubuntu.gpg").write_bytes(ubuntu_keys)
    (work / "surface.gpg").write_bytes(keyring)
    for d in ("state/lists/partial", "cache/archives/partial"):
        (work / "apt" / d).mkdir(parents=True, exist_ok=True)
    ub = f"[signed-by={work}/ubuntu.gpg]"
    comps = "main restricted universe multiverse"
    (work / "sources.list").write_text(
        f"deb {ub} http://archive.ubuntu.com/ubuntu {codename} {comps}\n"
        f"deb {ub} http://archive.ubuntu.com/ubuntu {codename}-updates {comps}\n"
        f"deb {ub} http://security.ubuntu.com/ubuntu {codename}-security {comps}\n"
        f"deb [arch=amd64 signed-by={work}/surface.gpg] https://pkg.surfacelinux.com/debian release main\n")
    opts = []
    for k, v in (("Dir::State", work / "apt/state"), ("Dir::State::status", work / "status"),
                 ("Dir::Cache", work / "apt/cache"), ("Dir::Etc::sourcelist", work / "sources.list"),
                 ("Dir::Etc::sourceparts", "-"), ("Dir::Etc::preferences", "/dev/null"),
                 ("Dir::Etc::preferencesparts", "-"), ("APT::Architecture", "amd64"),
                 ("APT::Architectures", "amd64"), ("Debug::NoLocking", "1"), ("APT::Sandbox::User", "")):
        opts += ["-o", f"{k}={v}"]
    log("reading the Ubuntu and linux-surface package lists ...")
    _run(["apt-get", *opts, "update"])
    log("downloading the Surface kernel and what it needs ...")
    _run(["apt-get", *opts, "install", "-y", "--download-only", "--no-install-recommends", *PACKAGES, str(app_deb)])
    debs = sorted((work / "apt/cache/archives").glob("*.deb"))
    if not any(d.name.startswith("linux-image-") and "surface" in d.name for d in debs):
        raise MediaBuildError("The Surface kernel wasn't among the downloads.")
    return debs + [app_deb]


# ------------------------------------------------------------------ the whole thing

def build(iso: str, out: str, log: Log, work_parent: str | None = None) -> str:
    check_tools()
    source, target = Path(iso).expanduser(), Path(out).expanduser()
    if not source.is_file():
        raise MediaBuildError(f"{iso} is not a file.")
    if target.resolve() == source.resolve():
        raise MediaBuildError("Choose a different name for the new image.")
    with tempfile.TemporaryDirectory(prefix="surface-media-", dir=work_parent or str(target.parent)) as tmp:
        work = Path(tmp)
        os.chmod(work, 0o700)
        log("reading the installer image ...")
        _run(["xorriso", "-osirrox", "on", "-indev", str(source), "-extract", "/.disk/info", str(work / "info"),
              "-extract", "/casper/filesystem.squashfs", str(work / "fs.squashfs")])
        codename = release_of((work / "info").read_text(errors="replace"))

        def cat(path: str) -> bytes:
            return _run(["unsquashfs", "-cat", str(work / "fs.squashfs"), path]).stdout
        status, ubuntu_keys = cat("var/lib/dpkg/status"), cat("usr/share/keyrings/ubuntu-archive-keyring.gpg")
        conf = unpackfs_conf(cat("etc/calamares/modules/unpackfs.conf").decode())
        (work / "fs.squashfs").unlink()
        keyring = surface_keyring(work)
        (work / "app").mkdir()
        app = work / "app" / usbkit.fetch_release_deb(work / "app", log)
        debs = download_packages(work, codename, status, ubuntu_keys, keyring, app, log)
        log(f"{len(debs)} packages, {sum(d.stat().st_size for d in debs) // 1024 ** 2} MiB")

        payload_tree(work / "payload", debs, keyring)
        layer = work / "layer/etc/calamares/modules"
        layer.mkdir(parents=True)
        (layer / "unpackfs.conf").write_text(conf)
        for name in ("payload", "layer"):
            _run(["mksquashfs", str(work / name), str(work / f"{name}.squashfs"), "-all-root", "-noappend",
                  "-no-xattrs"])
        log("writing the new image ...")
        target.unlink(missing_ok=True)
        _run(["xorriso", "-indev", str(source), "-outdev", str(target), "-boot_image", "any", "replay",
              "-map", str(work / "layer.squashfs"), LAYER, "-map", str(work / "payload.squashfs"), PAYLOAD])
    log(f"wrote {target}")
    return str(target)


if __name__ == "__main__":
    import sys
    build(sys.argv[1], sys.argv[2], lambda line: print(line, flush=True))
