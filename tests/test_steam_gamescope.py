
import pytest
from conftest import put

from surface_companion import gpuapps, steamgs, sysfs
from surface_companion.fixes import steam
from surface_companion.fixes.base import Ctx

APPS = "/usr/share/applications"
PANEL = "/sys/class/drm/card0-eDP-1"


@pytest.fixture
def home(root, monkeypatch):
    monkeypatch.setenv("HOME", "/home/me")
    monkeypatch.setattr(sysfs, "have", lambda c: True)
    monkeypatch.setattr(steamgs, "gamescope_path", lambda: "/usr/games/gamescope")
    monkeypatch.setattr(steamgs, "steam_running", lambda: False)
    put(root, f"{APPS}/steam.desktop",
        "[Desktop Entry]\nType=Application\nName=Steam\nExec=/usr/games/steam %U\nCategories=Game;\n")
    put(root, f"{PANEL}/status", "connected\n")
    put(root, f"{PANEL}/modes", "3000x2000\n1920x1280\n")
    return root


def entry():
    return (gpuapps.user_dir() / "steam.desktop").read_text()


# ------------------------------------------------------------------ the numbers

def test_the_game_size_is_the_screens_shape_scaled_and_even():
    assert steamgs.render_size((3000, 2000), "quality") == (2010, 1340)
    assert steamgs.render_size((3000, 2000), "performance") == (1500, 1000)
    assert steamgs.render_size((3000, 2000), "native") == (3000, 2000)
    assert steamgs.render_size((1920, 1080), "balanced") == (1132, 638)


def test_native_size_prefers_the_built_in_screen(home):
    put(home, "/sys/class/drm/card0-DP-2/status", "connected\n")
    put(home, "/sys/class/drm/card0-DP-2/modes", "3840x2160\n")
    assert steamgs.native_size() == (3000, 2000)


def test_native_size_ignores_disconnected_screens(home):
    put(home, f"{PANEL}/status", "disconnected\n")
    assert steamgs.native_size() is None


# ------------------------------------------------------------------ the command

def test_command_scales_up_with_fsr_to_the_native_mode():
    cmd = steamgs.command({**steamgs.DEFAULTS, "auto": False}, ["/usr/games/steam", "%U"], (3000, 2000))
    assert cmd[:11] == ["gamescope", "-W", "3000", "-H", "2000", "-w", "2010", "-h", "1340", "-f", "-e"]
    assert cmd[cmd.index("-F") + 1] == "fsr"
    assert cmd[cmd.index("--sharpness") + 1] == "5"                   # 15 of 20, counted from the sharpest end
    assert cmd[cmd.index("--") + 1:] == ["/usr/games/steam", "-gamepadui", "%U"]


def test_command_options_follow_the_settings():
    cfg = {**steamgs.DEFAULTS, "auto": False, "filter": "nearest", "fps_limit": 40, "overlay": True, "mode": "desktop"}
    cmd = steamgs.command(cfg, ["steam"], (1920, 1080), mango=True)
    assert "--sharpness" not in cmd and "--framerate-limit" in cmd and "--mangoapp" in cmd
    assert cmd[cmd.index("--") + 1:] == ["env", "-u", "GAMESCOPE_WAYLAND_DISPLAY", "steam"]
    inner = steamgs.command(cfg, ["steam"], (1920, 1080), desktop="KDE")
    assert inner[inner.index("--") + 1:] == ["env", "-u", "GAMESCOPE_WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP=KDE", "steam"]
    assert "-e" not in cmd                                  # Steam integration would open Big Picture
    assert "-e" in steamgs.command({**cfg, "mode": "bigpicture"}, ["steam"], (1920, 1080))
    assert "--mangoapp" not in steamgs.command(cfg, ["steam"], (1920, 1080), mango=False)


def test_command_without_a_known_screen_lets_gamescope_pick_the_size():
    cmd = steamgs.command({**steamgs.DEFAULTS, "auto": False}, ["steam"], None)
    assert "-W" not in cmd and "-w" not in cmd and "-f" in cmd


# ------------------------------------------------------------------ settings

def test_settings_default_to_off_and_survive_junk(home):
    assert steamgs.settings() == steamgs.DEFAULTS
    put(home, "/home/me/.config/surface-companion/steam-gamescope.json",
        '{"enabled": true, "scale": "huge", "sharpness": 99, "fps_limit": 7, "filter": 3}')
    cfg = steamgs.settings()
    assert cfg["enabled"] is True and cfg["scale"] == "quality" and cfg["sharpness"] == 20
    assert cfg["fps_limit"] == 0 and cfg["filter"] == "fsr"


def test_unknown_settings_are_refused(home):
    with pytest.raises(ValueError):
        steamgs.configure(color="red")


# ------------------------------------------------------------------ what runs

def test_nothing_changes_while_it_is_off(home):
    assert steamgs.plan(["/usr/games/steam", "%U"], env={}) == ["/usr/games/steam", "%U"]


def test_when_on_steam_starts_inside_gamescope(home):
    steamgs.configure(enabled=True, auto=False, scope="steam")
    run = steamgs.plan(["/usr/games/steam"], env={})
    assert run[0] == "/usr/games/gamescope"
    assert run[run.index("--") + 1:] == ["/usr/games/steam", "-gamepadui"]
    assert run[run.index("-w") + 1] == "2010"


@pytest.mark.parametrize("why", ["running", "inside", "silent", "missing"])
def test_it_steps_aside_when_it_should(home, monkeypatch, why):
    steamgs.configure(enabled=True, scope="steam")
    env, args = {}, ["/usr/games/steam", "steam://rungameid/10"]
    if why == "running":
        monkeypatch.setattr(steamgs, "steam_running", lambda: True)
    elif why == "inside":
        env = {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}
    elif why == "silent":
        args = ["/usr/games/steam", "-silent"]
    else:
        monkeypatch.setattr(steamgs, "gamescope_path", lambda: None)
    assert steamgs.plan(args, env=env) == args


# ------------------------------------------------------------------ the menu entry

def test_turning_it_on_rewrites_the_menu_entry_and_off_removes_it(home):
    gpuapps.sync()
    assert not (gpuapps.user_dir() / "steam.desktop").exists() or "surface-companion-steam" not in entry()
    steamgs.configure(enabled=True, scope="steam")
    assert "Exec=surface-companion-gpu surface-companion-steam /usr/games/steam %U" in entry()
    steamgs.configure(enabled=False)
    assert "surface-companion-steam" not in (entry() if (gpuapps.user_dir() / "steam.desktop").exists() else "")


def test_on_the_integrated_gpu_only_the_wrapper_is_added(home):
    gpuapps.choose("steam", "intel")
    steamgs.configure(enabled=True, scope="steam")
    assert "Exec=surface-companion-steam /usr/games/steam %U" in entry()


def test_with_automatic_gpu_choice_off_it_still_works_and_keeps_the_system_wide_nvidia_setting(home):
    put(home, "/usr/local/share/applications/steam.desktop", "Exec=env __NV_PRIME_RENDER_OFFLOAD=1 steam\n")
    gpuapps.set_automatic(False)
    steamgs.configure(enabled=True, scope="steam")
    assert "Exec=surface-companion-gpu surface-companion-steam /usr/games/steam %U" in entry()


def test_a_menu_entry_the_user_wrote_is_left_alone(home):
    put(home, "/home/me/.local/share/applications/steam.desktop", "[Desktop Entry]\nExec=mine\n")
    steamgs.configure(enabled=True, scope="steam")
    assert entry() == "[Desktop Entry]\nExec=mine\n"


def test_other_apps_are_not_wrapped(home):
    put(home, f"{APPS}/supertux.desktop",
        "[Desktop Entry]\nType=Application\nName=t\nExec=/usr/bin/supertux %U\nCategories=Game;\n")
    steamgs.configure(enabled=True, scope="steam")
    assert "surface-companion-steam" not in (gpuapps.user_dir() / "supertux.desktop").read_text()


# ------------------------------------------------------------------ the fixes

def test_the_fixes_follow_what_is_installed(home, monkeypatch):
    ctx = Ctx.__new__(Ctx)
    monkeypatch.setattr(steamgs, "gamescope_path", lambda: None)
    assert steam.gamescope_missing_applies(ctx) and steam.gamescope_missing_detect(ctx) == "available"
    with pytest.raises(RuntimeError, match="isn't installed"):
        steam.gamescope_apply(ctx, print)
    monkeypatch.setattr(steamgs, "gamescope_path", lambda: "/usr/games/gamescope")
    assert not steam.gamescope_missing_applies(ctx)
    assert steam.gamescope_detect(ctx) == "available"
    steam.gamescope_apply(ctx, print)
    assert steam.gamescope_detect(ctx) == "applied"
    steam.gamescope_revert(ctx, print)
    assert steam.gamescope_detect(ctx) == "available"


def _ctx(family):
    ctx = Ctx.__new__(Ctx)
    ctx.distro = type("D", (), {"family": family})()
    return ctx


def test_installing_gamescope_uses_the_distributions_package_manager(home, monkeypatch):
    seen = []
    monkeypatch.setattr(steam, "sh", lambda cmd, log, timeout=60: seen.append(cmd))
    monkeypatch.setattr(steam, "_apt_candidate", lambda: True)
    steam.gamescope_install(_ctx("debian"), print)
    assert seen == [["apt-get", "-o", "DPkg::Lock::Timeout=300", "install", "-y", "gamescope"]]    # waits for a lock
    with pytest.raises(RuntimeError):
        steam.gamescope_install(_ctx("other"), print)


def test_gamescope_install_refreshes_the_package_lists_and_then_says_what_is_missing(home, monkeypatch):
    seen = []
    monkeypatch.setattr(steam, "sh", lambda cmd, log, timeout=60: seen.append(cmd[-1]))
    answers = iter([False, True])
    monkeypatch.setattr(steam, "_apt_candidate", lambda: next(answers))
    steam.gamescope_install(_ctx("debian"), print)
    assert seen == ["update", "gamescope"]
    monkeypatch.setattr(steam, "_apt_candidate", lambda: False)
    with pytest.raises(RuntimeError, match="universe"):
        steam.gamescope_install(_ctx("debian"), print)


def test_a_failed_command_says_why(monkeypatch):
    from surface_companion.fixes import base
    r = type("R", (), {"returncode": 100, "stdout": "", "stderr": "Reading...\nE: Unable to locate package gamescope\n"})
    monkeypatch.setattr(base.sysfs, "run", lambda argv, timeout=0: r)
    with pytest.raises(RuntimeError, match=r"apt-get failed \(100\): E: Unable to locate package gamescope"):
        base.sh(["apt-get", "install", "gamescope"], lambda line: None)


def test_gamescope_is_found_where_a_session_path_often_leaves_it_out(home, monkeypatch):
    monkeypatch.undo()                                       # the real lookup, on the fake file system
    monkeypatch.setattr(sysfs, "ROOT", home)
    monkeypatch.setenv("PATH", "/nonexistent")
    assert steamgs.gamescope_path() is None
    put(home, "/usr/local/bin/gamescope", "#!/bin/sh\n").chmod(0o755)
    assert steamgs.gamescope_path() == "/usr/local/bin/gamescope"


def test_the_wrapper_starts_the_command_it_is_given(home, monkeypatch):
    started = []
    monkeypatch.setattr(steamgs.os, "execvp", lambda f, a: started.append(a))
    steamgs.main(["/usr/games/steam", "%U"])
    assert started == [["/usr/games/steam", "%U"]]           # off: Steam exactly as before
    steamgs.configure(enabled=True, scope="steam")
    steamgs.main(["/usr/games/steam"])
    assert started[1][0] == "/usr/games/gamescope" and started[1][-2:] == ["/usr/games/steam", "-gamepadui"]


# ------------------------------------------------------------------ auto mode and Steam's own link

def pci(root, device, vendor="0x10de", driver=True):
    put(root, "/sys/bus/pci/devices/0000:01:00.0/vendor", vendor + "\n")
    put(root, "/sys/bus/pci/devices/0000:01:00.0/class", "0x030000\n")
    put(root, "/sys/bus/pci/devices/0000:01:00.0/device", device + "\n")
    if driver:
        (root / "sys/bus/pci/devices/0000:01:00.0/driver").unlink(missing_ok=True)
        (root / "sys/bus/pci/drivers/nvidia").mkdir(parents=True, exist_ok=True)
        (root / "sys/bus/pci/devices/0000:01:00.0/driver").symlink_to(root / "sys/bus/pci/drivers/nvidia")


def test_auto_is_on_by_default_and_follows_the_graphics_chip(home):
    assert steamgs.settings()["auto"] is True
    pci(home, "0x1c8d")                                   # the Surface Book 2's GTX 1050
    scale, why = steamgs.auto_scale((3000, 2000))
    assert 0.5 <= scale <= 0.55 and "Pascal" in why
    pci(home, "0x2504")
    assert steamgs.auto_scale((3000, 2000))[0] > 0.7      # a much stronger chip draws more


def test_auto_without_a_discrete_gpu_uses_the_cpus_graphics(home):
    put(home, "/proc/cpuinfo", "model name\t: Intel(R) Core(TM) i7-1065G7 CPU @ 1.30GHz\n")
    scale, why = steamgs.auto_scale((2256, 1504))
    assert "Iris" in why and 0.5 <= scale <= 0.6
    put(home, "/proc/cpuinfo", "model name\t: Intel(R) Core(TM) i5-8350U CPU @ 1.70GHz\n")
    assert steamgs.auto_scale((2256, 1504))[0] == 0.5     # never below half


def test_auto_never_upscales_a_small_screen_that_the_chip_handles(home):
    pci(home, "0x2504")
    scale, _ = steamgs.auto_scale((1280, 800))
    assert scale == 1.0
    assert steamgs.effective(steamgs.DEFAULTS, (1280, 800))["filter"] == "linear"


def test_auto_overrides_the_saved_size_and_scaler_but_off_does_not(home):
    pci(home, "0x1c8d")
    mine = {**steamgs.DEFAULTS, "auto": False, "scale": "ultra", "filter": "nis", "sharpness": 3}
    assert steamgs.effective(mine, (3000, 2000)) == mine
    on = steamgs.effective({**mine, "auto": True}, (3000, 2000))
    assert on["filter"] == "fsr" and on["scale"] < 0.6
    cmd = steamgs.command({**mine, "auto": True}, ["steam"], (3000, 2000))
    assert cmd[cmd.index("-F") + 1] == "fsr" and cmd[cmd.index("-w") + 1] != "2310"


def test_the_status_line_explains_what_auto_picked(home):
    pci(home, "0x1c8d")
    text = steamgs.describe_auto((3000, 2000))
    assert "Pascal" in text and "3000×2000" in text and "FSR" in text


def test_a_broken_link_from_steams_installer_does_not_stop_it(home):
    link = gpuapps.user_dir() / "steam.desktop"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to("/home/me/.steam/debian-installation/deb-installer/steam.desktop")      # points nowhere
    assert [a for a in gpuapps.apps() if a["id"] == "steam"][0]["yours"] is False
    steamgs.configure(enabled=True, scope="steam")
    assert not link.is_symlink() and "surface-companion-steam" in link.read_text()


def test_a_symlink_the_user_made_is_left_alone(home):
    target = home / "home/me/real.desktop"
    put(home, "/home/me/real.desktop", "[Desktop Entry]\nExec=mine\n")
    link = gpuapps.user_dir() / "steam.desktop"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    steamgs.configure(enabled=True, scope="steam")
    assert link.is_symlink() and target.read_text() == "[Desktop Entry]\nExec=mine\n"


def test_normal_window_mode_hides_the_gamescope_session_from_steam(home):
    steamgs.configure(enabled=True, auto=False, mode="desktop", scope="steam")
    run = steamgs.plan(["/usr/bin/steam"], env={"XDG_CURRENT_DESKTOP": "KDE"})
    assert run[run.index("--") + 1:] == ["env", "-u", "GAMESCOPE_WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP=KDE",
                                         "/usr/bin/steam"]
    steamgs.configure(mode="bigpicture")
    assert "env" not in steamgs.plan(["/usr/bin/steam"], env={"XDG_CURRENT_DESKTOP": "KDE"})


def test_the_lowest_scales_give_small_even_game_sizes():
    for name, f in (("low", 0.42), ("ultra-performance", 0.33), ("minimum", 0.25)):
        assert steamgs.SCALES[name] == f and name in steamgs.SCALE_LABELS
    w, h = steamgs.render_size((2496, 1664), "minimum")
    assert (w, h) == (624, 416)
    assert all(v % 2 == 0 for v in steamgs.render_size((2496, 1664), "ultra-performance"))
