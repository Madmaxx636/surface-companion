from types import SimpleNamespace

import pytest

from surface_companion import sysfs, updates


@pytest.fixture
def env(root, tmp_path, monkeypatch):
    monkeypatch.setenv("SC_STATE_DIR", str(tmp_path / "state"))
    calls = []
    out = {"apt-get -s": "Inst a\nInst b\nConf a\n"}

    def run(argv, **kw):
        calls.append(argv)
        text = next((v for k, v in out.items() if " ".join(argv).startswith(k)), "")
        return SimpleNamespace(returncode=0, stdout=text, stderr="")
    monkeypatch.setattr(sysfs, "run", run)
    monkeypatch.setattr(sysfs, "have", lambda c: c == "pkcon")
    return calls


def _mine(calls):
    """Update commands only: background threads from earlier UI tests may also use the faked runner."""
    return [c for c in calls if c[0] in ("apt-get", "dnf", "pacman", "flatpak", "fwupdmgr", "pkcon")]


def _only(*parts):
    updates.configure(True, {p: p in parts for p in updates.PARTS})


def test_off_by_default_and_does_nothing(env):
    assert updates.load()["enabled"] is False
    assert updates.run(lambda _: None, family="debian") is None and _mine(env) == []


def test_debian_upgrade_never_removes_and_refreshes_the_software_centre(env):
    _only("system")
    r = updates.run(lambda _: None, family="debian", now=lambda: 10_000)
    assert r["updated"]["system"] == 2 and not r["errors"]
    flat = [" ".join(c) for c in env]
    assert any(c.endswith("--with-new-pkgs upgrade") and " -y " in c for c in flat)
    assert not any("dist-upgrade" in c or "full-upgrade" in c or "autoremove" in c for c in flat)
    assert "pkcon refresh force" in flat
    assert updates.run(lambda _: None, family="debian", now=lambda: 10_100) is None      # throttled


def test_a_failing_part_is_reported_and_retried_next_time(env, monkeypatch):
    _only("system")
    monkeypatch.setattr(sysfs, "run", lambda argv, **kw: SimpleNamespace(returncode=1, stdout="", stderr="no network"))
    r = updates.run(lambda _: None, family="debian", now=lambda: 10_000)
    assert "no network" in r["errors"][0] and updates.load()["last_run"] == 0
    assert updates.describe(r)[0] == "An update failed"


def test_a_broken_source_is_skipped_not_fatal(env, monkeypatch):
    _only("system")

    def run(argv, **kw):
        env.append(argv)
        if argv == ["apt-get", "update"]:
            return SimpleNamespace(returncode=100, stdout="", stderr="E: The repository 'x' does not have a Release file.")
        return SimpleNamespace(returncode=0, stdout="Inst a\n" if "-s" in argv else "", stderr="")
    monkeypatch.setattr(sysfs, "run", run)
    r = updates.run(lambda _: None, family="debian", now=lambda: 10_000)
    assert r["updated"]["system"] == 1 and not r["errors"] and "Release file" in r["warnings"][0]


def test_low_battery_and_metered_connections_are_skipped(env, monkeypatch):
    _only("system")
    monkeypatch.setattr(updates, "why_not_now", lambda: "the battery is below 30%")
    assert updates.run(lambda _: None, family="debian", now=lambda: 10_000) is None and _mine(env) == []


def test_firmware_needs_mains_power(env, monkeypatch):
    monkeypatch.setattr(sysfs, "have", lambda c: True)
    monkeypatch.setattr(updates.automation, "on_ac", lambda: False)
    assert updates.update_firmware(lambda _: None) == 0 and _mine(env) == []


def test_app_updates_only_to_a_newer_release(env, monkeypatch):
    import io
    release = lambda tag: (lambda url, timeout=0: io.BytesIO(('{"tag_name": "%s"}' % tag).encode()))
    assert updates.update_app("debian", lambda _: None, release("v0.0.1")) is None
    monkeypatch.setattr(updates.usbkit, "fetch_release_deb", lambda d, log, opener: "x.deb")
    monkeypatch.setattr(updates, "CACHE", updates.state_path().parent / "cache")
    assert updates.update_app("debian", lambda _: None, release("v99.0.0")) == "99.0.0"
    assert _mine(env)[-1][:3] == ["apt-get", "install", "-y"]


def test_notification_text():
    r = {"updated": {"system": 1, "flatpak": 2, "firmware": 0, "app": "9.0.0"}, "errors": [], "restart": True}
    assert updates.describe(r) == ("Updates installed",
                                   "Updated 1 package, 2 Flatpak apps, Surface Companion 9.0.0. Restart soon to finish.")
    assert updates.describe({"updated": {}, "errors": []}) is None
