import pytest
from conftest import put

from surface_companion import steamgames, steamgs, steamvdf, sysfs

STEAM = "/home/me/.local/share/Steam"
CONFIG = f"{STEAM}/userdata/1234/config/localconfig.vdf"

LOCAL = '''"UserLocalConfigStore"
{
\t"Software"
\t{
\t\t"Valve"
\t\t{
\t\t\t"Steam"
\t\t\t{
\t\t\t\t"apps"
\t\t\t\t{
\t\t\t\t\t"70"
\t\t\t\t\t{
\t\t\t\t\t\t"LastPlayed"\t\t"1"
\t\t\t\t\t}
\t\t\t\t\t"220"
\t\t\t\t\t{
\t\t\t\t\t\t"LaunchOptions"\t\t"-windowed %command%"
\t\t\t\t\t}
\t\t\t\t}
\t\t\t}
\t\t}
\t}
}
'''


def manifest(root, appid, name):
    put(root, f"{STEAM}/steamapps/appmanifest_{appid}.acf",
        f'"AppState"\n{{\n\t"appid"\t\t"{appid}"\n\t"name"\t\t"{name}"\n}}\n')


@pytest.fixture
def steam(root, monkeypatch):
    monkeypatch.setenv("HOME", "/home/me")
    monkeypatch.setattr(steamgames, "steam_running", lambda: False)
    monkeypatch.setattr(steamgs, "gamescope_path", lambda: "/usr/games/gamescope")
    monkeypatch.setattr(sysfs, "have", lambda c: False)
    put(root, CONFIG, LOCAL)
    manifest(root, 70, "Half-Life")
    manifest(root, 220, "Half-Life 2")
    manifest(root, 400, "Portal")
    manifest(root, 1493710, "Proton Experimental")
    manifest(root, 228980, "Steamworks Common Redistributables")
    manifest(root, 1628350, "Steam Linux Runtime 3.0 (sniper)")
    return root


def options(root):
    tree = steamvdf.parse((root / CONFIG.lstrip("/")).read_text())
    apps = steamvdf.child(tree, "UserLocalConfigStore")
    for key in ("Software", "Valve", "Steam", "apps"):
        apps = steamvdf.child(apps, key)
    return {k: steamvdf.get(v, "LaunchOptions") for k, v in apps}


def test_the_file_format_survives_a_round_trip():
    assert steamvdf.roundtrips(LOCAL)
    assert not steamvdf.roundtrips('"a"\n{\n"b" "unterminated\n}\n')
    assert not steamvdf.roundtrips(LOCAL.replace("\t", "    "))


def test_tools_are_not_treated_as_games(steam):
    assert steamgames.installed_games() == {"70": "Half-Life", "220": "Half-Life 2", "400": "Portal"}


def test_every_game_without_its_own_option_gets_ours_and_your_own_are_kept(steam):
    steamgs.configure(enabled=True)
    assert options(steam) == {"70": steamgames.OPTION, "220": "-windowed %command%", "400": steamgames.OPTION}
    assert (steam / (CONFIG + steamgames.BACKUP).lstrip("/")).read_text() == LOCAL      # untouched copy kept
    assert steamgs.last_note == "2 games changed."


def test_running_it_again_changes_nothing(steam):
    steamgs.configure(enabled=True)
    before = (steam / CONFIG.lstrip("/")).read_text()
    assert steamgames.sync(True) == ""
    assert (steam / CONFIG.lstrip("/")).read_text() == before


def test_a_game_installed_later_is_picked_up(steam):
    steamgs.configure(enabled=True)
    manifest(steam, 500, "Left 4 Dead")
    steamgames.sync(True)
    assert options(steam)["500"] == steamgames.OPTION


def test_clearing_the_option_on_one_game_leaves_it_out_for_good(steam):
    steamgs.configure(enabled=True)
    text = (steam / CONFIG.lstrip("/")).read_text().replace(f'\t\t"{steamgames.OPTION}"', '\t\t""', 1)
    (steam / CONFIG.lstrip("/")).write_text(text)
    steamgames.sync(True)
    steamgames.sync(True)
    assert list(options(steam).values()).count("") == 1


def test_turning_it_off_removes_only_our_option(steam):
    steamgs.configure(enabled=True)
    steamgs.configure(enabled=False)
    assert options(steam) == {"70": None, "220": "-windowed %command%", "400": None}
    assert steamgames.OPTION not in (steam / CONFIG.lstrip("/")).read_text()


def test_nothing_is_written_while_steam_is_running(steam, monkeypatch):
    monkeypatch.setattr(steamgames, "steam_running", lambda: True)
    steamgs.configure(enabled=True)
    assert (steam / CONFIG.lstrip("/")).read_text() == LOCAL and "running" in steamgs.last_note


def test_a_file_that_would_not_round_trip_is_left_alone(steam):
    put(steam, CONFIG, LOCAL.replace("\t", "  "))
    steamgs.configure(enabled=True)
    assert (steam / CONFIG.lstrip("/")).read_text() == LOCAL.replace("\t", "  ")
    assert "safely" in steamgs.last_note


def test_whole_steam_mode_does_not_touch_the_games(steam):
    steamgs.configure(enabled=True, scope="steam")
    assert (steam / CONFIG.lstrip("/")).read_text() == LOCAL


# ------------------------------------------------------------------ the game command

def test_a_game_starts_inside_gamescope_with_the_chosen_scaling(steam):
    put(steam, "/sys/class/drm/card0-eDP-1/status", "connected\n")
    put(steam, "/sys/class/drm/card0-eDP-1/modes", "3000x2000\n")
    steamgs.configure(enabled=True, auto=False, scale="performance", filter="fsr", fps_limit=60)
    run = steamgs.plan_game(["/games/hl2.sh", "-novid"], env={})
    assert run[0] == "/usr/games/gamescope" and run[run.index("-w") + 1] == "1500" and "-e" not in run
    assert run[run.index("--") + 1:] == ["/games/hl2.sh", "-novid"]
    assert run[run.index("--framerate-limit") + 1] == "60"


@pytest.mark.parametrize("why", ["off", "whole", "inside", "missing"])
def test_a_game_runs_as_it_is_when_it_should(steam, monkeypatch, why):
    env = {}
    steamgs.configure(enabled=why != "off", scope="steam" if why == "whole" else "games")
    if why == "inside":
        env = {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}
    if why == "missing":
        monkeypatch.setattr(steamgs, "gamescope_path", lambda: None)
    assert steamgs.plan_game(["game", "--x"], env=env) == ["game", "--x"]


def test_the_game_launcher_runs_what_it_is_given(steam, monkeypatch):
    seen = []
    monkeypatch.setattr(steamgs.os, "execvp", lambda f, a: seen.append(a))
    steamgs.configure(enabled=False)
    steamgs.game_main(["game", "-x"])
    assert seen == [["game", "-x"]]
    assert steamgs.game_main([]) == 2


# ------------------------------------------------------------------ gamescope crashing on start

@pytest.fixture
def fake_gamescope(steam, monkeypatch, tmp_path):
    """A stand-in gamescope that does what the test script says, and a game that leaves a mark when it runs."""
    mark = tmp_path / "game-ran"
    game = tmp_path / "game.sh"
    game.write_text(f"#!/bin/sh\necho ran >> {mark}\n")
    game.chmod(0o755)
    gs = tmp_path / "gamescope"
    monkeypatch.setattr(steamgs, "gamescope_path", lambda: str(gs))
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

    def make(body):
        gs.write_text("#!/bin/sh\n" + body + "\n")
        gs.chmod(0o755)
        steamgs.configure(enabled=True, auto=False)
    make.game, make.mark = str(game), mark
    return make


def run_game(game, monkeypatch):
    """game_main ends by replacing the process when it falls back; catch that instead."""
    started = []
    monkeypatch.setattr(steamgs.os, "execvp", lambda f, a: started.append(a))
    return steamgs.game_main([game]), started


def test_a_gamescope_that_aborts_on_start_falls_back_to_the_game_and_says_why(fake_gamescope, monkeypatch):
    fake_gamescope("echo 'terminate called after throwing an instance of std::runtime_error' >&2\nkill -ABRT $$")
    code, started = run_game(fake_gamescope.game, monkeypatch)
    assert started == [[fake_gamescope.game]]
    note = steamgs.last_failure()
    assert "SIGABRT" in note and "terminate called" in note and "without it" in note


def test_a_gamescope_that_runs_normally_is_left_alone_and_clears_the_old_note(fake_gamescope, monkeypatch):
    fake_gamescope("exit 0")
    steamgs.failure_file().parent.mkdir(parents=True, exist_ok=True)
    steamgs.failure_file().write_text("2026-01-01 00:00: old\n")
    code, started = run_game(fake_gamescope.game, monkeypatch)
    assert code == 0 and started == [] and steamgs.last_failure() == ""


def test_the_games_own_failure_is_not_mistaken_for_a_gamescope_crash(fake_gamescope, monkeypatch):
    fake_gamescope("exit 3")
    code, started = run_game(fake_gamescope.game, monkeypatch)
    assert code == 3 and started == [] and steamgs.last_failure() == ""


def test_on_a_hybrid_laptop_only_the_game_goes_to_nvidia_not_gamescope(steam):
    steamgs.configure(enabled=True, auto=False)
    prime = {"__NV_PRIME_RENDER_OFFLOAD": "1", "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
             "__VK_LAYER_NV_optimus": "NVIDIA_only"}
    run = steamgs.plan_game(["/games/hl2.sh", "-novid"], env={**prime, "HOME": "/home/me"})
    gs = run.index("/usr/games/gamescope")
    assert run[:1] == ["env"] and run[1:gs] == ["-u", "__NV_PRIME_RENDER_OFFLOAD", "-u", "__GLX_VENDOR_LIBRARY_NAME",
                                                 "-u", "__VK_LAYER_NV_optimus"]
    inner = run[run.index("--") + 1:]
    assert inner[0] == "env" and "__VK_LAYER_NV_optimus=NVIDIA_only" in inner and inner[-2:] == ["/games/hl2.sh", "-novid"]
    plain = steamgs.plan_game(["/games/hl2.sh"], env={})
    assert plain[0] == "/usr/games/gamescope" and plain[-1] == "/games/hl2.sh"       # nothing to move on an Intel-only laptop


def test_gamescope_is_told_to_use_the_chip_that_drives_the_screen(steam):
    put(steam, "/sys/class/drm/card1-eDP-1/status", "connected\n")
    put(steam, "/sys/class/drm/card1/device/vendor", "0x8086\n")
    put(steam, "/sys/class/drm/card1/device/device", "0x5917\n")
    put(steam, "/sys/class/drm/card0-DP-2/status", "connected\n")           # an external screen is not the one
    assert steamgs.display_gpu() == "8086:5917"
    steamgs.configure(enabled=True, auto=False)
    run = steamgs.plan_game(["/games/g"], env={"DRI_PRIME": "1"})
    assert run[run.index("--prefer-vk-device") + 1] == "8086:5917"
    assert "-u" in run and "DRI_PRIME" in run[:run.index("/usr/games/gamescope")]          # DRI_PRIME is moved too


def test_every_graphics_or_library_setting_moves_from_gamescope_to_the_game(steam):
    steamgs.configure(enabled=True, auto=False)
    env = {"VK_ICD_FILENAMES": "/usr/share/vulkan/icd.d/nvidia_icd.json", "MESA_VK_DEVICE_SELECT": "10de:1c8d",
           "LD_PRELOAD": "gameoverlayrenderer.so", "LD_LIBRARY_PATH": "/steam/lib", "HOME": "/home/me",
           "WAYLAND_DISPLAY": "wayland-0", "XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"}
    run = steamgs.plan_game(["/games/g"], env=env)
    outer, inner = run[:run.index("/usr/games/gamescope")], run[run.index("--") + 1:]
    for name in ("VK_ICD_FILENAMES", "MESA_VK_DEVICE_SELECT", "LD_PRELOAD", "LD_LIBRARY_PATH"):
        assert name in outer and any(x.startswith(name + "=") for x in inner)
    for name in ("HOME", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "DISPLAY"):      # the display ones must stay gamescope's own
        assert name not in outer and not any(x.startswith(name + "=") for x in inner)


def test_the_failure_note_lists_what_was_moved(fake_gamescope, monkeypatch):
    monkeypatch.setenv("VK_ICD_FILENAMES", "/usr/share/vulkan/icd.d/nvidia_icd.json")
    fake_gamescope("echo oops >&2\nkill -ABRT $$")
    run_game(fake_gamescope.game, monkeypatch)
    text = steamgs.failure_file().read_text()
    assert "VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/nvidia_icd.json" in text


def test_changed_settings_apply_to_the_next_game_without_touching_steam(root, monkeypatch):
    """The launch option stays the same; the wrapper reads the settings each time a game starts."""
    from surface_companion import steamgs
    monkeypatch.setattr(steamgs, "gamescope_path", lambda: "/usr/bin/gamescope")
    monkeypatch.setattr(steamgs, "native_size", lambda: (2496, 1664))
    monkeypatch.setattr(steamgs, "display_gpu", lambda: "")
    monkeypatch.delenv("GAMESCOPE_WAYLAND_DISPLAY", raising=False)
    steamgs.configure(enabled=True, auto=False, scale="quality", filter="fsr", fps_limit=0)
    a = steamgs.plan_game(["game"], {})
    steamgs.configure(scale="minimum", fps_limit=30)
    b = steamgs.plan_game(["game"], {})
    assert a != b and "624" in b and "30" in b
    steamgs.configure(enabled=False)
    assert steamgs.plan_game(["game"], {}) == ["game"]          # switching off needs no restart either


# ------------------------------------------------------------------ restarting Steam to finish setup

def _steam_home(steam, monkeypatch, running):
    """The standard test Steam folder, with a fake process list: Steam running or not, a game running or not."""
    from types import SimpleNamespace
    import subprocess
    state = {"steam": running, "reaper": False, "calls": []}
    monkeypatch.setattr(steamgames, "steam_running", lambda: state["steam"])

    def run(argv, **kw):
        state["calls"].append(argv)
        if argv[:2] == ["pgrep", "-x"]:
            return SimpleNamespace(returncode=0 if state[argv[2]] else 1, stdout="", stderr="")
        if argv[:2] == ["steam", "-shutdown"]:
            state["steam"] = False
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(sysfs, "run", run)
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: started.append(argv))
    return state, started, steam / CONFIG.lstrip("/")


def test_pending_sees_games_that_still_need_the_option_even_while_steam_runs(steam, monkeypatch):
    state, started, cfg = _steam_home(steam, monkeypatch, running=True)
    before = cfg.read_text()
    assert steamgames.pending(True) is True
    assert cfg.read_text() == before                                  # looking changes nothing


def test_restart_closes_steam_sets_games_up_and_starts_it_again(steam, monkeypatch):
    state, started, cfg = _steam_home(steam, monkeypatch, running=True)
    msg = steamgames.restart_steam(True, sleep=lambda s: None)
    assert ["steam", "-shutdown"] in state["calls"] and started == [["steam"]]
    assert steamgames.OPTION in cfg.read_text() and "Steam is starting again" in msg
    assert steamgames.pending(True) is False


def test_restart_refuses_while_a_game_is_running(steam, monkeypatch):
    state, started, cfg = _steam_home(steam, monkeypatch, running=True)
    state["reaper"] = True
    msg = steamgames.restart_steam(True, sleep=lambda s: None)
    assert "game is running" in msg and ["steam", "-shutdown"] not in state["calls"] and started == []


def test_restart_gives_up_politely_when_steam_will_not_close(steam, monkeypatch):
    state, started, cfg = _steam_home(steam, monkeypatch, running=True)
    orig = sysfs.run
    monkeypatch.setattr(sysfs, "run", lambda argv, **kw: orig(["true"], **kw) if argv[:2] == ["steam", "-shutdown"] else orig(argv, **kw))
    msg = steamgames.restart_steam(True, wait=2, sleep=lambda s: None)
    assert "didn't close" in msg and started == [] and steamgames.OPTION not in cfg.read_text()
