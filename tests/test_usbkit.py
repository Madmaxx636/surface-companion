"""The setup bundle for another Surface: a generated install script, a README and the app's .deb."""
import hashlib
import json
import os
import subprocess

import pytest

from surface_companion.pkg import catalog, planner, usbkit

KEY_FPR = catalog.KEY_FPR_SUFFIX


def script(model="Surface Book 2", family="debian", deb=None):
    return usbkit.render_script(model, family, deb)


@pytest.mark.parametrize("family", ["debian", "fedora", "arch"])
def test_script_is_valid_shell_for_every_family(family, tmp_path):
    p = tmp_path / "s.sh"
    p.write_text(script(family=family))
    for shell in ("sh", "bash"):
        r = subprocess.run([shell, "-n", str(p)], capture_output=True, text=True)
        assert r.returncode == 0, (shell, r.stderr)


def test_plan_for_another_machine_ignores_this_one(root, monkeypatch):
    monkeypatch.setattr(planner, "repo_present", lambda d: True)                    # this machine already has the repo
    monkeypatch.setattr(planner, "active_session_users", lambda: ["someone"])
    steps = [s.kind for s in usbkit.make_plan("Surface Book 2", "debian").steps]
    assert steps[:3] == ["key", "write", "cmd"]                                     # repository steps are still there
    users = [s.argv for s in usbkit.make_plan("Surface Book 2", "debian").steps if "--machine" in " ".join(s.argv)]
    assert users == []                                                              # no logged-in user's units
    assert ["systemctl", "--global", "enable", "surface-dtx-userd.service"] in [s.argv for s in usbkit.make_plan("Surface Book 2", "debian").steps]


def test_components_per_model():
    assert usbkit.component_ids("Surface Book 2") == ["kernel", "iptsd", "secureboot", "dtx"]
    assert usbkit.component_ids("Surface Laptop 3") == ["kernel", "iptsd", "secureboot"]


def test_each_family_gets_its_own_repository_and_install_commands():
    deb, fed, arch = script(family="debian"), script(family="fedora"), script(family="arch")
    assert "apt-get install -y linux-surface linux-headers-surface iptsd linux-surface-secureboot-mok surface-dtx-daemon" in deb
    assert "/etc/apt/sources.list.d/linux-surface.list" in deb and "deb [arch=amd64 signed-by=" in deb
    assert "dnf install -y --allowerasing kernel-surface iptsd surface-secureboot surface-dtx-daemon" in fed
    assert "pkg.surfacelinux.com/fedora/linux-surface.repo" in fed
    assert "pacman-key --lsign-key " + KEY_FPR in arch and "[linux-surface]" in arch and "linux-firmware-marvell" in arch
    assert "\nverified_key /" in deb and "\nverified_key /" in arch and "\nverified_key /" not in fed   # fedora's repo file has no key step


def test_script_refuses_the_wrong_distribution(tmp_path):
    p = tmp_path / "s.sh"
    p.write_text(script(family="fedora").replace(". /etc/os-release 2>/dev/null || true", "ID=ubuntu; ID_LIKE=debian; PRETTY_NAME=Ubuntu"))
    r = subprocess.run(["sh", str(p), "--dry-run"], capture_output=True, text=True)
    assert r.returncode == 1 and "is for Fedora, but this system is Ubuntu" in r.stderr
    assert "dnf" not in r.stdout


def run_dry(text, tmp_path, os_release="ID=ubuntu; ID_LIKE=debian; PRETTY_NAME=Ubuntu"):
    p = tmp_path / "s.sh"
    p.write_text(text.replace(". /etc/os-release 2>/dev/null || true", os_release))
    return subprocess.run(["sh", str(p), "--dry-run"], capture_output=True, text=True)


def test_dry_run_prints_everything_and_changes_nothing(tmp_path):
    r = run_dry(script(family="debian", deb="surface-companion_0.4.3_all.deb"), tmp_path)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "$ apt-get update" in out and "$ apt-get install -y linux-surface" in out
    assert "$ write /etc/apt/sources.list.d/linux-surface.list" in out
    assert f"(would check the fingerprint ends with {KEY_FPR})" in out
    assert "$ systemctl --global enable surface-dtx-userd.service" in out
    assert "TLS" not in out and not os.path.exists("/etc/apt/sources.list.d/linux-surface.list.tmp")
    for dist_, rel in (("fedora", "ID=fedora; ID_LIKE=; PRETTY_NAME=Fedora"), ("arch", "ID=arch; ID_LIKE=; PRETTY_NAME=Arch")):
        r = run_dry(script(family=dist_), tmp_path, rel)
        assert r.returncode == 0, (dist_, r.stderr)
        assert "$ dnf install" in r.stdout if dist_ == "fedora" else "$ pacman -Syu" in r.stdout


def test_key_check_accepts_the_right_fingerprint_and_refuses_another(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "gpg").write_text('#!/bin/sh\ncase "$1" in\n--show-keys) echo "fpr:::::::::$FPR:" ;;\n'
                                '--dearmor) shift; shift; shift; cat "$1" > "$0.out" ;;\nesac\n')
    (bindir / "gpg").chmod(0o755)
    key = tmp_path / "key.asc"
    key.write_text("KEY")
    text = usbkit._PRELUDE.format(model="x", family_name="y", script="s", case_arms="  *) ;;", key_url="u", fpr=KEY_FPR)
    text = text.split("case \" $ID")[0] + text.split("esac\n", 1)[1]                  # drop the os-release check
    text = text.replace("set -e\n", "set -e\nid() { echo 0; }\n", 1)                   # pretend to be root
    body = text + f'fetch() {{ cp "{key}" "$2"; }}\nverified_key "{tmp_path}/out.asc"\n'
    p = tmp_path / "k.sh"
    p.write_text(body)
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "FPR": "ABCDEF0123456789" + KEY_FPR}
    r = subprocess.run(["sh", str(p)], capture_output=True, text=True, env=env)
    assert r.returncode == 0 and "key fingerprint verified" in r.stdout and (tmp_path / "out.asc").read_text() == "KEY"
    (tmp_path / "out.asc").unlink()
    env["FPR"] = "0000000000000000"
    r = subprocess.run(["sh", str(p)], capture_output=True, text=True, env=env)
    assert r.returncode == 1 and "Refusing to use it" in r.stderr and not (tmp_path / "out.asc").exists()


# ---------------------------------------------------------------- the bundle on disk

DEB = b"fake deb"


class Resp:
    def __init__(self, data):
        self.data = data

    def read(self, n=-1):
        out, self.data = (self.data, b"") if n < 0 else (self.data[:n], self.data[n:])
        return out

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def opener(good=True):
    sha = hashlib.sha256(DEB).hexdigest() if good else "0" * 64
    release = {"tag_name": "v0.4.3", "assets": [
        {"name": "surface-companion_0.4.3_all.deb", "browser_download_url": "https://x/deb"},
        {"name": "surface-companion_0.4.3_all.deb.sha256", "browser_download_url": "https://x/sha"}]}

    def fake(url, timeout=0):
        return Resp({"https://api.github.com/repos/Madmaxx636/surface-companion/releases/latest": json.dumps(release).encode(),
                     "https://x/deb": DEB, "https://x/sha": f"{sha}  surface-companion_0.4.3_all.deb\n".encode()}[url])
    return fake


def test_bundle_has_script_readme_and_a_verified_deb(tmp_path):
    logs = []
    info = usbkit.build_bundle(str(tmp_path), "Surface Book 2", "debian", True, logs.append, opener())
    d = tmp_path / "surface-setup"
    assert info == {"folder": str(d), "script": "install-surface.sh", "deb": "surface-companion_0.4.3_all.deb"}
    assert (d / "surface-companion_0.4.3_all.deb").read_bytes() == DEB
    assert (d / "surface-companion_0.4.3_all.deb.sha256").read_text().startswith(hashlib.sha256(DEB).hexdigest())
    text = (d / "install-surface.sh").read_text()
    assert 'apt-get install -y "$here/surface-companion_0.4.3_all.deb"' in text and os.access(d / "install-surface.sh", os.X_OK)
    readme = (d / "README.txt").read_text()
    assert "Surface Book 2" in readme and "--dry-run" in readme and "Disk-Encryption" in readme
    assert any("checksum verified" in l for l in logs)


def test_a_wrong_checksum_stops_the_bundle_and_leaves_no_deb(tmp_path):
    with pytest.raises(usbkit.BundleError, match="does not match"):
        usbkit.build_bundle(str(tmp_path), "Surface Book 2", "debian", True, lambda l: None, opener(good=False))
    assert not list((tmp_path / "surface-setup").glob("*.deb"))


def test_bundle_without_the_app_or_for_other_families_needs_no_network(tmp_path):
    def no_network(*a, **k):
        raise AssertionError("no download expected")
    info = usbkit.build_bundle(str(tmp_path), "Surface Laptop 3", "fedora", True, lambda l: None, no_network)
    assert info["deb"] is None
    assert "no package for this distribution" in (tmp_path / "surface-setup/install-surface.sh").read_text()
    info = usbkit.build_bundle(str(tmp_path / "x") if False else str(tmp_path), "Surface Book 2", "debian", False, lambda l: None, no_network)
    assert info["deb"] is None and "Install Surface Companion" not in (tmp_path / "surface-setup/install-surface.sh").read_text()


def test_bad_input_is_refused(tmp_path):
    with pytest.raises(usbkit.BundleError, match="Unknown model"):
        usbkit.build_bundle(str(tmp_path), "Surface Toaster", "debian", False, lambda l: None)
    with pytest.raises(usbkit.BundleError, match="not a folder"):
        usbkit.build_bundle(str(tmp_path / "nope"), "Surface Book 2", "debian", False, lambda l: None)
    with pytest.raises(usbkit.BundleError, match="Unsupported distribution"):
        usbkit.build_bundle(str(tmp_path), "Surface Book 2", "gentoo", False, lambda l: None)


def test_release_without_a_checksum_file_is_refused(tmp_path):
    rel = {"tag_name": "v1", "assets": [{"name": "surface-companion_1_all.deb", "browser_download_url": "https://x/deb"}]}
    fake = lambda url, timeout=0: Resp(json.dumps(rel).encode())  # noqa: E731
    with pytest.raises(usbkit.BundleError, match="no .deb with a checksum"):
        usbkit.fetch_release_deb(tmp_path, lambda l: None, fake)


# ---------------------------------------------------------------- the Software page card

def test_software_page_card_makes_the_bundle_in_the_chosen_folder(root, monkeypatch, tmp_path):
    from surface_companion.ui import pages
    from test_ui import _win
    app, w, saved = _win(monkeypatch)
    page = w.pages["software"]
    page._app = app
    w.set_advanced(True)
    assert page.prep_model.currentData() == "Surface Book 2" and page.prep_family.itemData(0) == "debian"
    assert page.prep_model.count() == len(usbkit.MODELS) and page.prep_app.isChecked()
    seen, toasts = [], []
    monkeypatch.setattr(pages.QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path)))
    monkeypatch.setattr(usbkit, "build_bundle", lambda *a: seen.append(a[:4]) or {"folder": str(tmp_path / "surface-setup")})
    monkeypatch.setattr(page.b, "run_local", lambda fn, ok=None, err=None: ok(fn()))
    monkeypatch.setattr(page.win, "toast", toasts.append)
    page.prep_family.setCurrentIndex(page.prep_family.findData("arch"))
    page.prepare()
    assert seen == [(str(tmp_path), "Surface Book 2", "arch", True)]
    assert toasts == [f"Setup folder written to {tmp_path / 'surface-setup'}"] and page.prep_btn.isEnabled()
    monkeypatch.setattr(pages.QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: ""))
    page.prepare()                                                                            # cancelled: nothing happens
    assert len(seen) == 1
    monkeypatch.setattr(pages.QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path)))

    def boom(*a):
        raise usbkit.BundleError("no network")
    monkeypatch.setattr(usbkit, "build_bundle", boom)
    monkeypatch.setattr(page.b, "run_local", lambda fn, ok=None, err=None: _call_err(fn, err))
    page.prepare()
    assert toasts[-1] == "no network" and page.prep_btn.isEnabled()
    w.close()


def _call_err(fn, err):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        err(e)
