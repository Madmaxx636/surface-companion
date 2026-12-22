import io
import json
from types import SimpleNamespace

import pytest

from surface_companion import sysfs, updates


@pytest.fixture
def env(root, tmp_path, monkeypatch):
    monkeypatch.setenv("SC_STATE_DIR", str(tmp_path / "state"))
    calls = []
    out = {"apt-get -s": "Inst linux-image-surface\nInst iptsd\nConf iptsd\n"}

    def run(argv, **kw):
        calls.append(argv)
        text = next((v for k, v in out.items() if " ".join(argv).startswith(k)), "")
        return SimpleNamespace(returncode=0, stdout=text, stderr="")
    monkeypatch.setattr(sysfs, "run", run)
    monkeypatch.setattr(updates, "surface_packages", lambda family: ["linux-surface", "iptsd"])
    return calls


def _mine(calls):
    """Update commands only: background threads from earlier UI tests may also use the faked runner."""
    return [c for c in calls if c[0] in ("apt-get", "dnf", "pacman", "flatpak", "fwupdmgr", "pkcon")]


def _only(*parts):
    updates.configure(True, {p: p in parts for p in updates.PARTS})


def test_off_by_default_and_does_nothing(env):
    assert updates.load()["enabled"] is False
    assert updates.run(lambda _: None, family="debian") is None and _mine(env) == []


def test_only_the_surface_packages_are_upgraded(env, root):
    from conftest import put
    put(root, "/etc/apt/sources.list.d/linux-surface.list", "deb [arch=amd64] https://pkg.surfacelinux.com/debian release main\n")
    _only("surface")
    r = updates.run(lambda _: None, family="debian", now=lambda: 10_000)
    assert r["updated"]["surface"] == 2 and not r["errors"]
    cmds = _mine(env)
    assert "Dir::Etc::sourcelist=/etc/apt/sources.list.d/linux-surface.list" in cmds[0]
    assert cmds[-1][-4:] == ["install", "--only-upgrade", "linux-surface", "iptsd"]
    flat = " ".join(" ".join(c) for c in cmds)
    assert " upgrade" not in flat.replace("--only-upgrade", "") and "flatpak" not in flat and "fwupd" not in flat
    assert updates.run(lambda _: None, family="debian", now=lambda: 10_100) is None      # throttled


def test_debian_list_comes_from_the_linux_surface_index(root, monkeypatch):
    from conftest import put
    put(root, "/var/lib/apt/lists/pkg.surfacelinux.com_debian_dists_release_main_binary-amd64_Packages",
        "Package: linux-image-surface\nVersion: 1\n\nPackage: iptsd\n\nPackage: libwacom-surface\n")
    monkeypatch.setattr(sysfs, "run", lambda argv, **kw: SimpleNamespace(returncode=0, stderr="", stdout=(
        "install ok installed linux-image-surface\ninstall ok installed iptsd\ninstall ok installed firefox\n"
        "deinstall ok config-files libwacom-surface\n")))
    assert updates.surface_packages("debian") == ["iptsd", "linux-image-surface"]


def test_never_removes_anything(env, monkeypatch):
    _only("surface")
    monkeypatch.setattr(sysfs, "run", lambda argv, **kw: env.append(argv) or SimpleNamespace(
        returncode=0, stdout="Inst linux-surface\nRemv something-else\n" if "-s" in argv else "", stderr=""))
    r = updates.run(lambda _: None, family="debian", now=lambda: 10_000)
    assert "remove" in r["errors"][0] and not any("-y" in c for c in _mine(env))


def test_arch_is_not_partially_upgraded(env):
    _only("surface")
    r = updates.run(lambda _: None, family="arch", now=lambda: 10_000)
    assert _mine(env) == [] and "pacman -Syu" in r["warnings"][0]


def test_a_broken_source_is_skipped_not_fatal(env, monkeypatch):
    _only("surface")

    def run(argv, **kw):
        env.append(argv)
        if argv[:2] == ["apt-get", "update"]:
            return SimpleNamespace(returncode=100, stdout="", stderr="E: The repository 'x' does not have a Release file.")
        return SimpleNamespace(returncode=0, stdout="Inst iptsd\n" if "-s" in argv else "", stderr="")
    monkeypatch.setattr(sysfs, "run", run)
    r = updates.run(lambda _: None, family="debian", now=lambda: 10_000)
    assert r["updated"]["surface"] == 1 and not r["errors"] and "Release file" in r["warnings"][0]


def test_a_failing_part_is_reported_and_retried_next_time(env, monkeypatch):
    _only("surface")
    monkeypatch.setattr(sysfs, "run", lambda argv, **kw: SimpleNamespace(returncode=1, stdout="", stderr="no network"))
    r = updates.run(lambda _: None, family="debian", now=lambda: 10_000)
    assert "no network" in r["errors"][0] and updates.load()["last_run"] == 0
    assert updates.describe(r)[0] == "An update failed"


def test_low_battery_and_metered_connections_are_skipped(env, monkeypatch):
    _only("surface")
    monkeypatch.setattr(updates, "why_not_now", lambda: "the battery is below 30%")
    assert updates.run(lambda _: None, family="debian", now=lambda: 10_000) is None and _mine(env) == []


def test_old_settings_carry_over_and_flatpak_and_firmware_are_gone(env):
    p = updates.state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"enabled": True, "parts": {"app": True, "system": False, "flatpak": True, "firmware": True}}))
    assert updates.load()["parts"] == {"app": True, "surface": False}


def test_app_updates_only_to_a_newer_release(env, monkeypatch):
    release = lambda tag: (lambda url, timeout=0: io.BytesIO(('{"tag_name": "%s"}' % tag).encode()))
    assert updates.update_app("debian", lambda _: None, release("v0.0.1")) is None
    monkeypatch.setattr(updates.usbkit, "fetch_release_deb", lambda d, log, opener, progress=None, release=None: "x.deb")
    monkeypatch.setattr(updates, "CACHE", updates.state_path().parent / "cache")
    assert updates.update_app("debian", lambda _: None, release("v99.0.0")) == "99.0.0"
    assert _mine(env)[-1][:3] == ["apt-get", "install", "-y"]


def test_notification_text():
    r = {"updated": {"surface": 2, "app": "9.0.0"}, "errors": [], "restart": True}
    assert updates.describe(r) == ("Updates installed",
                                   "Updated 2 Surface packages, Surface Companion 9.0.0. Restart soon to finish.")
    assert updates.describe({"updated": {}, "errors": []}) is None


def test_a_run_says_what_it_is_doing_and_clears_it_at_the_end(env, monkeypatch):
    seen = []
    real = updates.step
    monkeypatch.setattr(updates, "step", lambda text, percent=None: (seen.append(text), real(text, percent)))
    monkeypatch.setattr(updates, "surface_packages", lambda family: ["iptsd"])
    _only("surface")
    updates.run(lambda _: None, family="debian", now=lambda: 10**9)
    assert any("Installing" in t for t in seen)
    assert updates.load()["running"] is None


def test_the_download_reports_how_far_it_got(tmp_path):
    from test_usbkit import opener
    got = []
    updates.usbkit.fetch_release_deb(tmp_path, lambda _: None, opener(), lambda n, total: got.append(n))
    assert got and got == sorted(got)


def test_notification_names_the_packages():
    r = {"updated": {"surface": 5, "app": None}, "errors": [], "restart": False,
         "packages": ["linux-image-surface", "iptsd", "libwacom-surface", "surface-control", "x"]}
    title, text = updates.describe(r)
    assert "linux-image-surface, iptsd, libwacom-surface and 2 more" in text


def test_app_status_says_when_a_newer_release_exists_and_survives_being_offline(monkeypatch):
    from surface_companion import __version__
    release = lambda tag: (lambda url, timeout=0: io.BytesIO(('{"tag_name": "%s"}' % tag).encode()))
    monkeypatch.setattr(updates, "_app_cache", None)
    assert updates.app_status("debian", release("v99.0.0"))["available"] is True
    monkeypatch.setattr(updates, "_app_cache", None)
    st = updates.app_status("debian", release("v" + __version__))
    assert st["available"] is False and st["latest"] == __version__
    monkeypatch.setattr(updates, "_app_cache", None)

    def offline(*a, **k):
        raise OSError("no network")
    st = updates.app_status("fedora", offline)
    assert st["available"] is False and "no network" in st["error"] and st["installable"] is False


# ---------------------------------------------------------------- stable and beta channels

def test_beta_versions_sort_before_their_release_and_after_the_one_before():
    v = updates._version
    assert v("0.20.0") < v("0.20.1~beta.1") < v("0.20.1~beta.2") < v("0.20.1") < v("0.21.0~beta.1")
    assert v("v0.20.1-beta.3") == v("0.20.1~beta.3") == v("0.20.1.beta.3") and v("0.19.4") < v("0.20.0")


def _releases(*tags):
    body = json.dumps([{"tag_name": t, "draft": False} for t in tags])
    return lambda url, timeout=0: io.BytesIO(body.encode())


def test_channel_defaults_to_stable_and_beta_writes_and_removes_its_apt_source(env, root):
    assert updates.channel() == "stable"
    updates.set_channel("beta")
    assert updates.channel() == "beta"
    assert "Suites: beta" in (root / "etc/apt/sources.list.d/surface-companion-beta.sources").read_text()
    updates.set_channel("stable")
    assert updates.channel() == "stable" and not (root / "etc/apt/sources.list.d/surface-companion-beta.sources").exists()
    with pytest.raises(ValueError):
        updates.set_channel("nightly")


def test_beta_offers_the_newest_build_and_stable_ignores_prereleases(env, monkeypatch):
    from surface_companion import __version__
    major = "99.0.0"
    monkeypatch.setattr(updates, "_app_cache", None)
    updates.set_channel("beta")
    st = updates.app_status("debian", _releases(f"v{major}~beta.2".replace("~", "-"), "v98.0.0", f"v{major}-beta.1"))
    assert st["channel"] == "beta" and st["latest"] == "99.0.0-beta.2" and st["available"] is True
    updates.set_channel("stable")                                           # switching forgets the beta answer
    st = updates.app_status("debian", lambda url, timeout=0: io.BytesIO(b'{"tag_name": "v%s"}' % __version__.encode()))
    assert st["channel"] == "stable" and st["available"] is False and st["latest"] == __version__
