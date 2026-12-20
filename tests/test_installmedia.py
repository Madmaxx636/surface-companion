import os
import subprocess

import pytest

from surface_companion.pkg import catalog, installmedia as im


def test_only_supported_kubuntu_releases():
    assert im.release_of('Kubuntu 26.04.1 LTS "Resolute Raccoon" - Release amd64 (20260826)') == "resolute"
    for bad in ("Ubuntu 26.04 LTS", "Kubuntu 24.04 LTS"):
        with pytest.raises(im.MediaBuildError):
            im.release_of(bad)


def test_payload_is_added_to_what_the_installer_unpacks():
    original = '---\nunpack:\n    -   source: "/cdrom/casper/filesystem.squashfs"\n        sourcefs: "squashfs"\n        destination: ""\n'
    conf = im.unpackfs_conf(original)
    assert conf.startswith(original.rstrip("\n")) and '"/cdrom/surface/payload.squashfs"' in conf
    with pytest.raises(im.MediaBuildError):
        im.unpackfs_conf("---\nsomething: else\n")


def test_payload_tree_is_runnable_and_has_valid_scripts(tmp_path):
    deb = tmp_path / "a.deb"
    deb.write_bytes(b"x")
    root = tmp_path / "p"
    im.payload_tree(root, [deb], b"key")
    here = root / "opt/surface-setup"
    for name in ("setup.sh", "popup.sh"):
        assert os.access(here / name, os.X_OK)
        subprocess.run(["sh", "-n", str(here / name)], check=True)
    setup = (here / "setup.sh").read_text()
    assert catalog.APT_LINE in setup and "@APT_LINE@" not in setup
    assert (here / "debs/a.deb").exists() and (root / "etc/xdg/autostart/surface-setup.desktop").exists()


def test_secure_boot_off_leaves_out_the_key_package(tmp_path):
    body = im.SETUP_SH.split('mode="$1"')[1].split("apt-get")[0]
    for n in ("linux-image-surface_1.deb", "linux-surface-secureboot-mok_1.deb"):
        (tmp_path / "debs").mkdir(exist_ok=True)
        (tmp_path / "debs" / n).write_bytes(b"")
    for mode, count in (("off", 1), ("keep", 2)):
        r = subprocess.run(["sh", "-c", f'here={tmp_path}; mode={mode}; {body} echo $#'], capture_output=True, text=True)
        assert r.stdout.strip() == str(count)


def test_a_newer_kubuntu_is_named_by_its_own_image():
    assert im.release_of('Kubuntu 26.10 "Stoic Skink" - Release amd64 (20261015)') == "stoic"
    assert im.release_of('Kubuntu 28.04 LTS "Quick Quokka" - Release amd64') == "quick"
    with pytest.raises(im.MediaBuildError):
        im.release_of('Kubuntu 24.04 LTS "Noble Numbat" - Release amd64')
