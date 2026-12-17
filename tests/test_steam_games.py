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
