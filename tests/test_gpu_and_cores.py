import subprocess

import pytest
from conftest import put

from surface_companion import actions, gpuapps, recorder, sysfs
from surface_companion.hw import cores

APPS = "/usr/share/applications"


def app(root, app_id, categories, extra=""):
    put(root, f"{APPS}/{app_id}.desktop",
        f"[Desktop Entry]\nType=Application\nName={app_id}\nExec=/usr/bin/{app_id} %U\nCategories={categories};\n{extra}")


@pytest.fixture
def apps(root, monkeypatch):
    monkeypatch.setenv("HOME", "/home/me")
    monkeypatch.setattr(sysfs, "have", lambda c: True)
    app(root, "firefox", "Network;WebBrowser")
    app(root, "supertux", "Game;ArcadeGame")
    return root


def mine(app_id):
    return gpuapps.user_dir() / f"{app_id}.desktop"


def test_games_go_to_nvidia_and_browsers_stay_on_intel(apps):
    assert {a["id"]: a["gpu"] for a in gpuapps.apps()} == {"supertux": "nvidia", "firefox": "intel"}
    assert gpuapps.sync() == 1 and gpuapps.sync() == 0
    assert "Exec=surface-companion-gpu /usr/bin/supertux %U" in mine("supertux").read_text()
    assert not mine("firefox").exists()


def test_choices_can_be_changed_and_switched_off(apps):
    gpuapps.choose("firefox", "nvidia")
    gpuapps.choose("supertux", "intel")
    assert mine("firefox").exists() and not mine("supertux").exists()
    gpuapps.set_automatic(False)
    assert not mine("firefox").exists()


def test_intel_wins_over_the_system_wide_steam_entry(apps):
    app(apps, "steam", "Game")
    put(apps, "/usr/local/share/applications/steam.desktop", "Exec=env __NV_PRIME_RENDER_OFFLOAD=1 steam\n")
    gpuapps.choose("steam", "intel")
    assert "Exec=/usr/bin/steam %U" in mine("steam").read_text()


def test_a_menu_entry_the_user_made_is_left_alone(apps):
    put(apps, "/home/me/.local/share/applications/supertux.desktop", "[Desktop Entry]\nExec=mine\n")
    gpuapps.sync()
    assert mine("supertux").read_text() == "[Desktop Entry]\nExec=mine\n"
    gpuapps.set_automatic(False)
    assert mine("supertux").exists()


def cpu(root, cores_=4, threads=2):
    for core in range(cores_):
        for t in range(threads):
            n = core + t * cores_
            base = f"{cores.CPU}/cpu{n}"
            put(root, f"{base}/topology/core_id", str(core))
            if n:
                put(root, f"{base}/online", "1")


def test_cores_are_switched_off_with_their_second_threads(root):
    cpu(root)
    cores.set_cores(2, True)
    assert [cores._online(n) for n in range(8)] == [True, True, False, False, True, True, False, False]
    assert cores.state()["on"] == 2 and cores.state()["cores"] == 4
    cores.set_cores(4, False)
    assert [cores._online(n) for n in range(8)] == [True] * 4 + [False] * 4 and cores.state()["smt"] is False
    with pytest.raises(ValueError):
        cores.set_cores(0, True)


def test_core_choice_is_saved_and_forgotten_when_all_are_on(root):
    cpu(root)
    s = actions.Settings(path=root / "s.json")
    a = actions.build(s)["set_cpu_cores"]
    a.fn({"cores": 3, "smt": True})
    assert s.data["cpu_cores"] == [3, True]
    a.fn({"cores": 4, "smt": True})
    assert "cpu_cores" not in s.data


def test_recording_names_what_held_it_back():
    s = {"gpu": {"mhz": 900, "temp": 80, "reasons": ["Power limit"]}, "cpu": {"cores": [400, 500], "avg_mhz": 450},
         "load": [99, 10], "throttled": 0}
    text = " ".join(recorder.summarize([s] * 10))
    assert "'Power limit' 100%" in text and "below 1000 MHz 100%" in text and "single-core" in text
    assert "Too short" in recorder.summarize([])[0]


def test_recording_reads_the_built_in_graphics_and_ignores_a_missing_nvidia_chip():
    s = {"gpu": {"present": False}, "igpu": {"present": True, "mhz": 400, "max_mhz": 1100,
                                             "reasons": ["Sustained power limit (PL1)"]},
         "cpu": {"cores": [2800, 2900], "avg_mhz": 2850}, "load": [40, 10], "throttled": 0}
    text = " ".join(recorder.summarize([s] * 10))
    assert "NVIDIA" not in text
    assert "Intel graphics clock: 400 to 400 MHz" in text and "'Sustained power limit (PL1)' 100%" in text


def test_intel_graphics_state_reads_clock_and_throttle_reasons(root):
    card = "/sys/class/drm/card1"
    put(root, f"{card}/device/vendor", "0x8086\n")
    put(root, f"{card}/gt_act_freq_mhz", "650\n")
    put(root, f"{card}/gt_max_freq_mhz", "1100\n")
    put(root, f"{card}/gt/gt0/throttle_reason_status", "1\n")
    put(root, f"{card}/gt/gt0/throttle_reason_pl1", "1\n")
    put(root, f"{card}/gt/gt0/throttle_reason_thermal", "0\n")
    from surface_companion.hw import gpu
    assert gpu.intel() == {"present": True, "mhz": 650, "max_mhz": 1100, "reasons": ["Sustained power limit (PL1)"]}
    assert gpu.nvidia() == {"present": False}


def test_runner_passes_the_command_through():
    r = subprocess.run(["sh", "data/surface-companion-gpu", "echo", "a b"], capture_output=True, text=True)
    assert r.stdout == "a b\n"
