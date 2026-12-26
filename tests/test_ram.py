"""The memory manager, and the tablet-mode power limit."""
import subprocess

import pytest
from conftest import put

from surface_companion import actions, sysfs
from surface_companion.hw import posture, ram, throttle

SLICE = "/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice"
MiB, GiB = ram.MiB, ram.GiB
BROWSER = "app-org.mozilla.firefox-4242.scope"
CHAT = "app-com.discord.Discord@autostart.service"
SHELL = "app-kde-plasmashell-77.scope"


def meminfo(root, total=7.6, free=1.0):
    kb = {"MemTotal": total, "MemAvailable": free, "SwapTotal": 7.6, "SwapFree": 6.0}
    put(root, "/proc/meminfo", "".join(f"{k}: {int(v * GiB / 1024)} kB\n" for k, v in kb.items()))


def with_zram(root, stored=0, takes=0, used=0):
    put(root, "/proc/swaps", f"Filename Type Size Used Priority\n/dev/zram0 partition 8000000 {used} 100\n")
    put(root, "/sys/block/zram0/mm_stat", f"{stored} {stored // 3} {takes} 0 0 0 0 0")


def app(root, unit, mib, cpu=0, swapped=0, cache=300):
    put(root, f"{SLICE}/{unit}/memory.current", str(int((mib + cache) * MiB)))
    put(root, f"{SLICE}/{unit}/memory.stat", f"anon {int(mib * MiB)}\nfile {int(cache * MiB)}\nshmem 0\n")
    put(root, f"{SLICE}/{unit}/memory.swap.current", str(int(swapped * MiB)))
    put(root, f"{SLICE}/{unit}/cpu.stat", f"usage_usec {cpu}\nuser_usec 0\n")


@pytest.fixture
def pc(root, monkeypatch):
    """A small computer with compressed memory, little of it free, and a kernel that does what it is asked."""
    meminfo(root)
    with_zram(root)
    put(root, "/sys/fs/cgroup/user.slice/memory.reclaim", "")
    app(root, BROWSER, 3000)
    app(root, CHAT, 800)
    app(root, SHELL, 600)
    app(root, "dconf.service", 500)                      # a background service, not an app
    app(root, "app-org.kde.kcalc-9.scope", 40)           # too small to bother with
    asked = []

    def reclaim(unit, amount):
        asked.append((unit.rsplit("/", 1)[1], amount))
        put(root, f"{unit}/memory.stat", f"anon {ram.held(unit) - amount}\nshmem 0\n")
    monkeypatch.setattr(ram, "_reclaim", reclaim)
    monkeypatch.setattr(ram, "guard", lambda: None)
    return root, asked


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def keeper(tmp_path, **chosen):
    settings = actions.Settings(path=tmp_path / "settings.json")
    for k, v in chosen.items():
        settings.set(k, v)
    clock = Clock()
    return ram.Keeper(settings, clock), clock


def look(k, clock, after):
    clock.now += after
    k._next = 0
    k.tick()
    assert k.working.acquire(timeout=5)                  # wait for the compressing it may have started
    k.working.release()


def test_names_come_from_the_unit():
    assert ram.app_id(BROWSER) == "org.mozilla.firefox"
    assert ram.app_id(CHAT) == "com.discord.Discord"
    assert ram.app_id("app-geoclue\\x2ddemo\\x2dagent@autostart.service") == "geoclue-demo-agent"
    assert ram.app_id("app-gnome-org.gnome.Nautilus-99.scope") == "org.gnome.Nautilus"
    assert ram.app_id("snap.firefox.firefox-0b5c9a1e.scope") == "firefox"
    assert ram.app_id("app-proton\\x2dpass-3902.scope") == "proton-pass"
    assert ram.title("org.mozilla.firefox") == "Firefox"


def test_apps_are_listed_biggest_first_under_their_menu_names(pc):
    root, _ = pc
    put(root, "/usr/share/applications/org.mozilla.firefox.desktop", "[Desktop Entry]\nName=Firefox Web Browser\n")
    app(root, "app-org.mozilla.firefox-4300.scope", 500)           # a second window in its own unit: one app
    got = ram.apps()
    assert [a["id"] for a in got] == ["org.mozilla.firefox", "com.discord.Discord", "plasmashell", "org.kde.kcalc"]
    assert got[0]["memory"] == 3500 * MiB and len(got[0]["units"]) == 2
    assert ram.title(got[0]["id"]) == "Firefox Web Browser"


def test_on_by_itself_only_on_a_small_computer_with_compressed_memory(pc, tmp_path):
    root, _ = pc
    k, _clock = keeper(tmp_path)
    assert k.on()
    meminfo(root, total=15.4)
    assert not k.on()
    meminfo(root)
    put(root, "/proc/swaps", "Filename Type Size Used Priority\n")
    assert not k.on()
    with_zram(root)
    k.settings.set("ram_manager", False)
    assert not k.on()
    meminfo(root, total=15.4)
    k.settings.set("ram_manager", True)
    assert k.on()


def test_only_idle_apps_are_compressed_and_not_the_desktop(pc, tmp_path):
    root, asked = pc
    k, clock = keeper(tmp_path)
    look(k, clock, 0)
    assert not asked                                     # nothing is idle at first sight
    app(root, CHAT, 800, cpu=60_000_000)                 # the chat is doing something
    look(k, clock, ram.IDLE_AFTER + 5)
    assert {u for u, _ in asked} == {BROWSER}
    assert asked[0][1] <= 1500 * MiB                     # at most half
    assert k.last["apps"] == ["Firefox"] and k.last["moved"] == asked[0][1]


def test_it_stops_at_what_it_needs_and_leaves_an_app_alone_for_a_while(pc, tmp_path):
    root, asked = pc
    meminfo(root, free=1.7)                              # a little under a quarter of 7.6 GB
    k, clock = keeper(tmp_path)
    look(k, clock, 0)
    look(k, clock, ram.IDLE_AFTER + 5)
    need = int(7.6 * GiB) // 4 + int(7.6 * GiB) // 10 - int(1.7 * GiB)
    assert [u for u, _ in asked] == [BROWSER] and abs(asked[0][1] - need) < MiB
    look(k, clock, ram.CHECK_EVERY)
    assert [u for u, _ in asked] == [BROWSER, CHAT]      # still short: the next one, not the same again


def test_nothing_happens_while_there_is_room_or_nowhere_to_put_it(pc, tmp_path):
    root, asked = pc
    k, clock = keeper(tmp_path)
    meminfo(root, free=4)
    look(k, clock, 0)
    look(k, clock, ram.IDLE_AFTER + 5)
    meminfo(root)
    with_zram(root, used=7_900_000)                      # compressed memory is full
    look(k, clock, ram.CHECK_EVERY)
    put(root, "/proc/swaps", "Filename Type Size Used Priority\n")
    k.settings.set("ram_manager", True)
    look(k, clock, ram.CHECK_EVERY)
    assert not asked


def test_the_button_leaves_busy_apps_alone(pc):
    root, asked = pc
    said = []

    def busy_chat(_seconds):
        app(root, CHAT, 800, cpu=900_000)
    msg = ram.compress_now(said.append, sleep=busy_chat)
    assert [u for u, _ in asked] == [BROWSER] and asked[0][1] == 1500 * MiB
    assert msg == "Compressed 1.5 GB held by 1 idle app." and any("Firefox" in s for s in said)
    put(root, "/proc/swaps", "Filename Type Size Used Priority\n")
    with pytest.raises(RuntimeError, match="zram"):
        ram.compress_now(sleep=lambda s: None)


def test_older_kernels_get_the_plain_request(root, monkeypatch):
    import errno
    said = []

    def write(path, text):
        said.append(text)
        if "swappiness" in text:
            raise OSError(errno.EINVAL, "no")
    monkeypatch.setattr(sysfs, "write", write)
    ram._reclaim("/x", 5)
    assert said == ["5 swappiness=200", "5"]


def test_the_working_set_is_protected_while_on_and_put_back(pc, tmp_path):
    root, _ = pc
    put(root, ram.MIN_TTL, "0")
    k, clock = keeper(tmp_path)
    look(k, clock, 0)
    assert sysfs.read_int(ram.MIN_TTL) == ram.TTL_MS
    k.settings.set("ram_manager", False)
    look(k, clock, ram.CHECK_EVERY)
    assert sysfs.read_int(ram.MIN_TTL) == 0 and "ram_ttl_before" not in k.settings.data


def test_the_window_gets_what_it_shows(pc, tmp_path):
    root, _ = pc
    with_zram(root, stored=900 * MiB, takes=300 * MiB)
    put(root, "/proc/pressure/memory", "some avg10=12.50 avg60=1.00 avg300=0.00 total=1\nfull avg10=0.00\n")
    k, clock = keeper(tmp_path)
    look(k, clock, 0)
    clock.now += 200
    s = k.state()
    assert s["on"] and s["can"] and s["pressure"] == 12.5 and s["guard"] is None
    assert s["zram"] == {"size": 8000000 * 1024, "free": 8000000 * 1024, "stored": 900 * MiB, "takes": 300 * MiB}
    assert s["apps"][0]["name"] == "Firefox" and s["apps"][0]["idle"] == 200


def test_the_actions_save_the_choice(tmp_path):
    a = actions.build(settings := actions.Settings(path=tmp_path / "s.json"))
    a["set_ram_manager"].fn({"on": False})
    assert settings.data["ram_manager"] is False and isinstance(settings.ram, ram.Keeper)
    assert a["get_ram"].polkit == "" and a["compress_ram"].job


# ------------------------------------------------------------------ tablet mode

def test_a_switch_tells_when_it_is_a_tablet(root, monkeypatch):
    put(root, "/proc/bus/input/devices",
        'N: Name="Lid Switch"\nH: Handlers=event0\nB: SW=1\n\n'
        'N: Name="Microsoft Surface KIP Tablet Mode Switch"\nH: Handlers=event7\nB: SW=2\n')
    assert posture.switch_devices() == ["/dev/input/event7"]
    monkeypatch.setattr(posture, "_switched", lambda d: True)
    assert posture.tablet_mode() is True
    put(root, "/proc/bus/input/devices", 'N: Name="Lid Switch"\nH: Handlers=event0\nB: SW=1\n')
    assert posture.tablet_mode() is None                 # can't tell: the choice isn't offered
    monkeypatch.setattr(posture.book, "device_mode", lambda: "studio")
    assert posture.tablet_mode() is True
    monkeypatch.setattr(posture.book, "device_mode", lambda: "laptop")
    assert posture.tablet_mode() is False


def test_the_tablet_limit_counts_only_as_a_tablet_and_only_if_set(root, tmp_path, monkeypatch):
    from test_throttle import R, TCC, values
    monkeypatch.setenv("SC_STATE_DIR", str(tmp_path / "state"))
    put(root, "/proc/sys/kernel/random/boot_id", "boot-a")
    put(root, f"{TCC}/type", "TCC Offset")
    put(root, f"{TCC}/cur_state", "10")
    put(root, f"{R}/name", "package-0")
    for n, (kind, uw) in enumerate((("long_term", 25), ("short_term", 61))):
        put(root, f"{R}/constraint_{n}_name", kind)
        put(root, f"{R}/constraint_{n}_power_limit_uw", str(uw * 1_000_000))
    put(root, throttle.NO_TURBO, "0")
    monkeypatch.setattr(throttle.automation, "on_ac", lambda: True)
    tablet = [False]
    monkeypatch.setattr(throttle.posture, "tablet_mode", lambda: tablet[0])

    throttle.configure("ac", {"preset": "custom", "pl1": 20, "pl2": 40, "turbo": True})
    tablet[0] = True
    throttle.apply()
    assert throttle.current_source() == "ac" and values()[1] == 20_000_000      # tablet not set: the charger's
    throttle.configure("tablet", {"preset": "custom", "pl1": 8, "pl2": 12, "turbo": False})
    assert throttle.current_source() == "tablet" and values()[1:] == (8_000_000, 12_000_000, 1)
    s = throttle.state()
    assert s["source"] == "tablet" and s["power_source"] == "ac" and s["tablet"] == {"now": True}
    tablet[0] = False
    throttle.apply()
    assert values()[1:] == (20_000_000, 40_000_000, 0)


def test_the_service_applies_the_limits_as_soon_as_the_posture_changes(monkeypatch):
    from surface_companion.daemon import service
    applied, source = [], ["ac"]
    monkeypatch.setattr(service.throttle, "apply", lambda: applied.append(source[0]))
    monkeypatch.setattr(service.throttle, "hold_temperature", lambda: None)
    monkeypatch.setattr(service.throttle, "current_source", lambda: source[0])
    d = service.Daemon.__new__(service.Daemon)
    for tick in range(2, 10):                                # between the ten-second rounds
        if tick == 5:
            source[0] = "tablet"
        d._hold_thermal_limits()
    assert applied[:2] == ["ac", "tablet"] and len(applied) == 2   # the first round, then the change
