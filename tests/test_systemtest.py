import struct
import subprocess
import wave

import pytest

from conftest import put
from surface_companion import device, handson, stress, sysfs, systemtest as st
from surface_companion.pkg import distro as dist


def ctx(model="Surface Laptop 3", surface_kernel=True, family="laptop", cpu="intel"):
    return st.Ctx(device.Device(vendor="Microsoft Corporation", model=model, family=family, is_surface=True,
                                surface_kernel=surface_kernel, kernel="7.2.15-1-surface", cpu_vendor=cpu),
                  dist.Distro(id="ubuntu", family="debian"))


def fake_log(monkeypatch, text):
    monkeypatch.setattr(st, "_kernel_log", lambda: text)


# ------------------------------------------------------------------ health checks

def test_titles_match_the_checks_exactly(root, monkeypatch):
    assert list(st.TITLES) == st.check_ids()
    fake_log(monkeypatch, "")
    monkeypatch.setattr(sysfs, "run", lambda argv, timeout=10, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    for cid in st.check_ids():
        r = st.run_check(cid, ctx())
        assert r["id"] == cid and r["title"] == st.TITLES[cid], cid
        assert r["status"] in ("ok", "warn", "fail", "skip")


def test_kernel_check(root):
    assert st.run_check("kernel", ctx())["status"] == "ok"
    r = st.run_check("kernel", ctx(surface_kernel=False))
    assert r["status"] == "warn" and r["goto"] == "software"
    other = st.Ctx(device.Device(vendor="Dell", model="XPS"), dist.Distro())
    assert st.run_check("kernel", other)["status"] == "skip"


def test_keyboard_is_found_by_its_handlers_not_its_name(root):
    put(root, "/proc/bus/input/devices",
        'N: Name="Microsoft Surface 045E:09AE"\nH: Handlers=sysrq kbd event3 leds\n\n'
        'N: Name="Microsoft Surface 045E:09AF Touchpad"\nH: Handlers=mouse1 event4\n\n')
    assert st.run_check("input", ctx())["status"] == "ok"
    put(root, "/proc/bus/input/devices", 'N: Name="Microsoft Surface 045E:09AF Touchpad"\nH: Handlers=mouse1 event4\n\n')
    r = st.run_check("input", ctx())
    assert r["status"] == "warn" and "No keyboard" in r["detail"]


def test_touchpad_is_not_mistaken_for_a_touchscreen(root, monkeypatch):
    monkeypatch.setattr(sysfs, "run", lambda argv, timeout=10, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    put(root, "/proc/bus/input/devices", 'N: Name="Microsoft Surface 045E:09AF Touchpad"\nH: Handlers=mouse1 event4\n\n')
    assert st.run_check("touch", ctx())["status"] == "skip"
    put(root, "/proc/bus/input/devices", 'N: Name="IPTS 045E:0984 Touchscreen"\nH: Handlers=event9\n\n')
    r = st.run_check("touch", ctx())
    assert r["status"] == "warn" and "touch service" in r["detail"]


def test_battery_thresholds(root):
    b = "/sys/class/power_supply/BAT1"
    put(root, b + "/type", "Battery")
    put(root, b + "/capacity", "80")
    put(root, b + "/status", "Discharging")
    put(root, b + "/energy_full_design", "100")
    for full, want in (("95", "ok"), ("70", "warn"), ("50", "fail")):
        put(root, b + "/energy_full", full)
        assert st.run_check("battery", ctx())["status"] == want


def test_thermal_thresholds_and_throttling(root):
    put(root, "/sys/class/hwmon/hwmon0/name", "coretemp")
    put(root, "/sys/class/hwmon/hwmon0/temp1_label", "Package id 0")
    for temp, want in (("50000", "ok"), ("88000", "warn"), ("97000", "fail")):
        put(root, "/sys/class/hwmon/hwmon0/temp1_input", temp)
        assert st.run_check("thermal", ctx())["status"] == want
    put(root, "/sys/class/hwmon/hwmon0/temp1_input", "50000")
    put(root, "/sys/class/thermal/cooling_device1/type", "Processor")
    put(root, "/sys/class/thermal/cooling_device1/cur_state", "4")
    put(root, "/sys/class/thermal/cooling_device1/max_state", "10")
    assert st.run_check("thermal", ctx())["status"] == "warn"


def test_log_based_checks(root, monkeypatch):
    fake_log(monkeypatch, "ok line\nintel_pmc: fine\n")
    assert st.run_check("firmware", ctx())["status"] == "ok"
    assert st.run_check("kerrors", ctx())["status"] == "ok"
    fake_log(monkeypatch, "iwlwifi 0000:00:14.3: Direct firmware load for iwlwifi-so-a0.ucode failed with error -2\n")
    r = st.run_check("firmware", ctx())
    assert r["status"] == "warn" and "iwlwifi-so-a0.ucode" in r["detail"] and r["goto"] == "fixes"
    errs = "\n".join("ipts 0000:00:16.4: Failed to process buffer: -16" for _ in range(3))
    fake_log(monkeypatch, errs)
    r = st.run_check("kerrors", ctx())
    assert r["status"] == "warn" and "first from ipts" in r["detail"]
    fake_log(monkeypatch, errs.replace("buffer", "buffer\nipts failed to x") + "\n" + "\n".join(["surface error timeout"] * 30))
    assert st.run_check("kerrors", ctx())["status"] == "fail"
    fake_log(monkeypatch, None)
    assert st.run_check("firmware", ctx())["status"] == "skip"


def test_a_crashing_check_is_reported_as_skipped_not_raised(root, monkeypatch):
    monkeypatch.setattr(st, "c_display", lambda x: 1 / 0)
    monkeypatch.setattr(st, "CHECKS", [("display", st.c_display)])
    r = st.run_check("display", ctx())
    assert r["status"] == "skip" and "failed" in r["detail"]
    with pytest.raises(KeyError):
        st.run_check("nope", ctx())


def test_summary_and_report_text():
    res = [{"id": "a", "title": "A", "status": "ok", "detail": "fine", "hint": "", "goto": None},
           {"id": "b", "title": "B", "status": "warn", "detail": "hmm", "hint": "do x", "goto": None},
           {"id": "c", "title": "C", "status": "skip", "detail": "", "hint": "", "goto": None}]
    s = st.summarize(res)
    assert s["verdict"] == "warn" and s["counts"] == {"ok": 1, "warn": 1, "fail": 0, "skip": 1}
    assert st.summarize(res + [{"status": "fail"}])["verdict"] == "fail"
    t = st.report_text(res, {"model": "Surface Go 3", "kernel": "k", "distro": "Ubuntu"}, {"summary": "Held 3 GHz"})
    assert "Result: WARN" in t and "[PASS] A: fine" in t and "-> do x" in t and "Surface Go 3" in t and "Stress test: Held 3 GHz" in t
    assert "[SKIP] C" in t


def test_disk_check_warns_on_a_full_boot(root, monkeypatch):
    import shutil
    from collections import namedtuple
    U = namedtuple("U", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: U(10**10, 9 * 10**9, 100 * 1024 * 1024 if str(p).endswith("boot") else 10**10))
    (root / "boot").mkdir()
    r = st.run_check("disk", ctx())
    assert r["status"] == "warn" and "/boot" in r["detail"]


# ------------------------------------------------------------------ stress test

def burner_set(procs=2):
    class P:
        terminated = False
        def terminate(self): P.terminated = True
        def wait(self, timeout=None): return 0
        def kill(self): pass
    return [P() for _ in range(procs)], P


def run_stress(samples, seconds, abort_c=95.0, stop=lambda: False):
    procs, P = burner_set()
    it = iter([{"temp": 40.0, "clock": 3400, "throttle": 0, "fan": None}] + samples)
    logs = []
    r = stress.run(seconds, logs.append, spawn=lambda: procs, take=lambda: next(it), sleep=lambda s: None,
                   abort_c=abort_c, stop=stop)
    return r, P, logs


def s(temp, clock, throttle=0, fan=None):
    return {"temp": temp, "clock": clock, "throttle": throttle, "fan": fan}


def test_stress_ok_when_clocks_hold(monkeypatch):
    monkeypatch.setattr(stress, "precheck", lambda: None)
    r, P, _ = run_stress([s(70, 3000), s(75, 2950), s(76, 3000), s(77, 2980), s(78, 3000)], 5)
    assert r["status"] == "ok" and r["peak_temp"] == 78 and not r["throttled"] and P.terminated


def test_stress_warns_on_throttling_or_big_clock_drop(monkeypatch):
    monkeypatch.setattr(stress, "precheck", lambda: None)
    r, _, _ = run_stress([s(70, 3000), s(80, 2800, 1), s(85, 1800), s(86, 1500), s(86, 1400)], 5)
    assert r["status"] == "warn" and r["throttled"]
    r, _, _ = run_stress([s(70, 3000), s(80, 2900), s(85, 1900), s(86, 1700), s(86, 1700)], 5)
    assert r["status"] == "warn" and "slowed down" in r["summary"]


def test_stress_aborts_when_too_hot_and_always_kills_the_load(monkeypatch):
    monkeypatch.setattr(stress, "precheck", lambda: None)
    r, P, logs = run_stress([s(80, 3000), s(96, 2500), s(97, 2000), s(98, 1500), s(99, 1200)], 5)
    assert r["status"] == "fail" and "Stopped early" in r["summary"] and r["seconds"] == 2 and P.terminated


def test_stress_can_be_stopped_by_the_user_and_cleans_up_on_errors(monkeypatch):
    monkeypatch.setattr(stress, "precheck", lambda: None)
    n = {"i": 0}
    def stop():
        n["i"] += 1
        return n["i"] > 2
    r, P, _ = run_stress([s(60, 3000)] * 5, 5, stop=stop)
    assert r["status"] == "skip" and P.terminated
    procs, P = burner_set()
    def boom():
        raise RuntimeError("sensor died")
    calls = iter([s(40, 3400, 0), None])
    def take():
        v = next(calls)
        if v is None:
            boom()
        return v
    with pytest.raises(RuntimeError):
        stress.run(5, lambda l: None, spawn=lambda: procs, take=take, sleep=lambda x: None)
    assert P.terminated


def test_stress_refuses_bad_duration_and_low_battery(root):
    with pytest.raises(ValueError):
        stress.run(1, lambda l: None)
    with pytest.raises(ValueError):
        stress.run(9999, lambda l: None)
    b = "/sys/class/power_supply/BAT1"
    put(root, b + "/type", "Battery")
    put(root, b + "/capacity", "10")
    put(root, b + "/status", "Discharging")
    with pytest.raises(RuntimeError, match="Plug in"):
        stress.run(10, lambda l: None)


def test_stress_action_is_a_job_that_needs_control_permission(root, monkeypatch):
    from surface_companion import actions
    a = actions.build(actions.Settings(path=root / "s.json"))["stress_test"]
    assert a.job and a.polkit == actions.POLKIT_CONTROL


# ------------------------------------------------------------------ hands-on helpers

def test_usb_snapshot_and_diff(root):
    put(root, "/sys/bus/usb/devices/3-1/idVendor", "0781")
    put(root, "/sys/bus/usb/devices/3-1/idProduct", "5581")
    put(root, "/sys/bus/usb/devices/3-1/product", "Ultra")
    put(root, "/sys/bus/usb/devices/3-1/manufacturer", "SanDisk")
    put(root, "/sys/bus/usb/devices/3-1/removable", "removable")
    put(root, "/sys/bus/usb/devices/3-1/speed", "480")
    put(root, "/sys/bus/usb/devices/usb3/product", "xHCI")                  # root hub: ignored
    put(root, "/sys/bus/usb/devices/3-1:1.0/bInterfaceClass", "08")        # interface: ignored
    snap = handson.ports_snapshot()
    assert list(snap["usb"]) == ["3-1"] and snap["usb"]["3-1"]["name"] == "SanDisk Ultra"
    empty = {"usb": {}, "typec": {}, "displays": {}, "jacks": {}}
    assert handson.diff_snapshots(empty, snap) == ["USB device plugged in: SanDisk Ultra (480 Mb/s)"]
    assert handson.diff_snapshots(snap, empty) == ["USB device removed: SanDisk Ultra"]
    assert any("SanDisk Ultra" in ln for ln in handson.describe_ports(snap))


def test_typec_displays_and_jacks_diff(root, monkeypatch):
    put(root, "/sys/class/drm/card1-HDMI-A-1/status", "disconnected")
    put(root, "/sys/class/drm/card1-eDP-1/status", "connected")
    put(root, "/sys/class/typec/port0/data_role", "[host] device")
    old = handson.ports_snapshot()
    assert "eDP-1" not in old["displays"] and old["typec"]["port0"]["partner"] is False
    put(root, "/sys/class/drm/card1-HDMI-A-1/status", "connected")
    (root / "sys/class/typec/port0-partner").mkdir()
    put(root, "/sys/class/typec/port0/power_operation_mode", "usb_power_delivery")
    new = handson.ports_snapshot()
    ev = handson.diff_snapshots(old, new)
    assert "Display output HDMI-A-1: a screen connected" in ev
    assert any(e.startswith("USB-C port0: something connected") and "usb_power_delivery" in e for e in ev)
    new2 = {**new, "jacks": {"Headphone Jack": True}}
    assert handson.diff_snapshots(new, new2) == ["Headphone Jack: plugged in"]


def test_audio_jack_parsing_ignores_phantom_jacks(root, monkeypatch):
    txt = ("numid=18,iface=CARD,name='HDMI/DP,pcm=3 Jack'\n  ; type=BOOLEAN,access=r-------,values=1\n  : values=off\n"
           "numid=20,iface=CARD,name='Headphone Jack'\n  ; type=BOOLEAN,access=r-------,values=1\n  : values=on\n"
           "numid=21,iface=CARD,name='Speaker Phantom Jack'\n  ; type=BOOLEAN,access=r-------,values=1\n  : values=on\n")
    monkeypatch.setattr(sysfs, "have", lambda c: c == "amixer")
    monkeypatch.setattr(sysfs, "run", lambda argv, timeout=10, **kw: subprocess.CompletedProcess(argv, 0, txt, ""))
    assert handson.jacks() == {"HDMI/DP,pcm=3 Jack": False, "Headphone Jack": True}


def test_keyboard_attach_detach_events():
    both = {"keyboards": 1, "touchpads": 1}
    none = {"keyboards": 0, "touchpads": 0}
    assert handson.keyboard_events(both, none) == ["keyboard detached", "touchpad gone"]
    assert handson.keyboard_events(none, both) == ["keyboard attached", "touchpad back"]
    assert handson.keyboard_events(both, both) == []
    assert handson.detach_capable("book") and handson.detach_capable("pro") and not handson.detach_capable("laptop")


def test_tone_files_are_stereo_and_pan_correctly(tmp_path):
    for channel in ("left", "right", "both"):
        path = handson.tone_wav(str(tmp_path / f"{channel}.wav"), channel, seconds=0.2)
        with wave.open(path) as w:
            assert w.getnchannels() == 2 and w.getframerate() == 44100
            data = w.readframes(w.getnframes())
        samples = struct.unpack("<" + "h" * (len(data) // 2), data)
        left, right = samples[0::2], samples[1::2]
        assert (max(map(abs, left)) > 1000) == (channel in ("left", "both"))
        assert (max(map(abs, right)) > 1000) == (channel in ("right", "both"))
        assert max(map(abs, samples)) < 32767 * 0.3            # quiet enough not to hurt


def test_player_and_capture_tool_selection(root, monkeypatch):
    monkeypatch.setattr(handson.shutil, "which", lambda t: "/usr/bin/" + t if t == "paplay" else None)
    assert handson.player_cmd("/x.wav") == ["paplay", "/x.wav"]
    assert handson.capture_cmd("/dev/video0", "/o.jpg") is None
    monkeypatch.setattr(handson.shutil, "which", lambda t: "/usr/bin/" + t if t == "ffmpeg" else None)
    cmd = handson.capture_cmd("/dev/video2", "/o.jpg")
    assert cmd[0] == "ffmpeg" and "/dev/video2" in cmd and cmd[-1] == "/o.jpg" and "-update" in cmd
    monkeypatch.setattr(handson.shutil, "which", lambda t: None)
    assert handson.player_cmd("x") is None


def test_capture_nodes_only_include_picture_nodes(root):
    for n, idx, name in ((0, 0, "Front: color"), (1, 1, "Front: color"), (2, 0, "Front: IR"), (3, 1, "Front: IR")):
        put(root, f"/sys/class/video4linux/video{n}/index", str(idx))
        put(root, f"/sys/class/video4linux/video{n}/name", name)
    assert handson.capture_nodes() == [("/dev/video0", "Front: color"), ("/dev/video2", "Front: IR")]


def gs(temp, clock, gpu_mhz, gpu_max=1100, reasons=(), gpu_temp=None, watts=None):
    return {"temp": temp, "clock": clock, "throttle": 0, "fan": None, "gpu_mhz": gpu_mhz, "gpu_max": gpu_max,
            "gpu_reasons": list(reasons), "gpu_temp": gpu_temp, "gpu_watts": None, "watts": watts}


def run_both(samples, **kw):
    procs, P = burner_set()
    it = iter([gs(40, 3400, 300)] + samples)
    r = stress.run(5, lambda l: None, spawn=lambda: procs, take=lambda: next(it), sleep=lambda s: None, **kw)
    return r, P


def test_a_graphics_load_is_judged_by_its_clock_and_reasons(monkeypatch):
    monkeypatch.setattr(stress, "precheck", lambda: None)
    good = [gs(70, 3000, 1100, watts=25)] * 5
    r, P = run_both(good, gpu="intel")
    assert r["status"] == "ok" and "Intel graphics held about 1100 MHz of a possible 1100" in r["summary"] and r["peak_watts"] == 25
    assert "Package power up to 25 W" in r["summary"] and P.terminated
    slow = [gs(70, 3000, 1100), gs(75, 3000, 800), gs(80, 3000, 500), gs(80, 3000, 400), gs(80, 3000, 400)]
    r, _ = run_both(slow, gpu="intel")
    assert r["status"] == "warn" and "slowed down under load" in r["summary"] and r["gpu_mhz_end"] == 400
    hot = [gs(70, 3000, 1100, reasons=["Temperature (hardware)"])] * 5
    r, _ = run_both(hot, gpu="nvidia")
    assert r["status"] == "warn" and "NVIDIA graphics slowed down" in r["summary"] and "Temperature (hardware)" in r["summary"]


def test_a_graphics_only_run_loads_no_cpu_threads_and_a_hot_chip_stops_it(monkeypatch):
    monkeypatch.setattr(stress, "precheck", lambda: None)
    started = []
    it = iter([gs(40, 3400, 300)] + [gs(60, 3000, 1100, gpu_temp=80), gs(60, 3000, 1100, gpu_temp=93)] + [gs(60, 3000, 1100, gpu_temp=93)] * 3)
    r = stress.run(5, lambda l: None, spawn=lambda: started.append(1) or [], take=lambda: next(it), sleep=lambda s: None,
                   cpu=False, gpu="nvidia")
    assert not started and r["status"] == "fail" and "graphics chip reached 93" in r["summary"] and r["seconds"] == 2
    with pytest.raises(ValueError):
        stress.run(10, lambda l: None, cpu=False, gpu="")
    with pytest.raises(ValueError):
        stress.run(10, lambda l: None, gpu="amd")


def test_the_graphics_load_says_which_chip_it_ran_on():
    from surface_companion import gpuburn
    assert gpuburn.verdict("intel", {"renderer": "Mesa Intel(R) Iris(R)", "vendor": "Intel"}) == ""
    assert gpuburn.verdict("nvidia", {"renderer": "NVIDIA GeForce GTX 1050/PCIe/SSE2", "vendor": "NVIDIA Corporation"}) == ""
    assert "not on the NVIDIA chip" in gpuburn.verdict("nvidia", {"renderer": "Mesa Intel(R) UHD", "vendor": "Intel"})
    assert "could not start" in gpuburn.verdict("intel", {"error": "No OpenGL context could be made."})
    assert "did not report" in gpuburn.verdict("intel", {})
    env = gpuburn.offload_env("nvidia", {"PATH": "x"})
    assert env["__NV_PRIME_RENDER_OFFLOAD"] == "1" and env["__GLX_VENDOR_LIBRARY_NAME"] == "nvidia"
    assert "__NV_PRIME_RENDER_OFFLOAD" not in gpuburn.offload_env("intel", {"__NV_PRIME_RENDER_OFFLOAD": "1"})


def test_starting_the_graphics_load_reads_back_what_it_reports():
    import io
    from surface_companion import gpuburn

    class Fake:
        def __init__(self, argv, **kw):
            self.argv, self.kw = argv, kw
            self.stdout = io.StringIO('{"renderer": "Mesa Intel", "vendor": "Intel"}\nnot json\n{"frames": 12}\n')
    proc, info = gpuburn.start(20, "intel", popen=Fake)
    import time
    for _ in range(50):
        if "frames" in info:
            break
        time.sleep(0.02)
    assert info == {"renderer": "Mesa Intel", "vendor": "Intel", "frames": 12}
    assert proc.argv[-3:] == ["surface_companion.gpuburn", "20", "intel"] and "PYTHONPATH" in proc.kw["env"]


# ------------------------------------------------------------------ the GPU after the keyboard base comes back

def gpu_world(root, present=True, driver=True, base="1"):
    from conftest import put as _put
    if present:
        d = "/sys/bus/pci/devices/0000:02:00.0"
        _put(root, d + "/vendor", "0x10de")
        _put(root, d + "/class", "0x030200")
        _put(root, d + "/device", "0x1c8d")
    return root


def test_a_gpu_that_is_already_there_needs_no_rescan(root, monkeypatch):
    from surface_companion.hw import book
    gpu_world(root)
    monkeypatch.setattr(book, "state", lambda: {"dtx": True, "base_attached": True})
    r = book.rescan_dgpu(sleep=lambda s: None)
    assert r["result"] == "present" and not (root / "sys/bus/pci/rescan").exists()


def test_a_missing_gpu_is_looked_for_and_the_result_says_what_happened(root, monkeypatch):
    from surface_companion.hw import book
    monkeypatch.setattr(book, "state", lambda: {"dtx": True, "base_attached": True})
    put(root, "/sys/bus/pci/rescan", "0")
    logs = []
    r = book.rescan_dgpu(logs.append, sleep=lambda s: None)
    assert r["result"] == "missing" and (root / "sys/bus/pci/rescan").read_text() == "1"
    assert "no NVIDIA device on the PCI bus" in r["message"] and any("look again" in line for line in logs)
    real = book.sysfs.write

    def write(path, value):
        real(path, value)
        if str(path).endswith("pci/rescan"):
            gpu_world(root)                                    # the bus finds it after the rescan
    monkeypatch.setattr(book.sysfs, "write", write)
    assert book.rescan_dgpu(sleep=lambda s: None)["result"] == "rescued"


def test_nothing_is_rescanned_while_the_base_is_off(root, monkeypatch):
    from surface_companion.hw import book
    monkeypatch.setattr(book, "state", lambda: {"dtx": True, "base_attached": False})
    assert book.rescan_dgpu(sleep=lambda s: None)["result"] == "detached" and not (root / "sys/bus/pci/rescan").exists()


def test_the_watcher_looks_for_the_gpu_when_the_base_comes_back_but_not_more_than_every_30_seconds():
    from surface_companion import watcher
    t = {"now": 100.0}
    calls = []
    w = watcher.Watch("0000:00:1c.0", lambda m: None, now=lambda: t["now"], recover=lambda: calls.append(t["now"]))
    w.line("anything", watcher.DTX_UNIT)
    w.line("pcieport 0000:00:1c.0: pciehp: Slot(1): Card present")
    assert calls == [100.0]
    t["now"] = 120.0
    w.line("anything", watcher.DTX_UNIT)
    assert calls == [100.0]
    t["now"] = 135.0
    w.line("pcieport 0000:00:1c.0: pciehp: Slot(1): Link Up")
    assert calls == [100.0, 135.0]
    w.line("pcieport 0000:00:1d.0: pciehp: Slot(2): Link Up")           # another port: not ours
    assert len(calls) == 2


def test_rescan_action_is_a_job_that_needs_control_permission(root):
    from surface_companion import actions
    a = actions.build(actions.Settings(path=root / "s.json"))["rescan_dgpu"]
    assert a.job and a.polkit == actions.POLKIT_CONTROL


def test_the_base_state_counts_a_low_clipboard_battery_as_attached(root, monkeypatch):
    from surface_companion.hw import book
    assert book._attached(0x0001) is True and book._attached(0x1001) is True       # attached; attached but detach not feasible
    assert book._attached(0x0000) is False and book._attached(0x2002) is None


def test_a_gpu_with_the_module_loaded_but_no_driver_is_woken_and_bound(root, monkeypatch):
    from conftest import put as _put
    from surface_companion.hw import book
    gpu_world(root)
    d = "/sys/bus/pci/devices/0000:02:00.0"
    _put(root, d + "/power/control", "auto")
    _put(root, "/sys/module/nvidia/initstate", "live")
    _put(root, "/sys/bus/pci/drivers/nvidia/bind", "")
    monkeypatch.setattr(book, "state", lambda: {"dtx": True, "base_attached": True})
    real = book.sysfs.write

    def write(path, value):
        real(path, value)
        if str(path).endswith("drivers/nvidia/bind"):                  # the driver takes the chip
            (root / "sys/bus/pci/drivers/nvidia").mkdir(parents=True, exist_ok=True)
            link = root / ("sys/bus/pci/devices/0000:02:00.0/driver")
            link.symlink_to(root / "sys/bus/pci/drivers/nvidia")
    monkeypatch.setattr(book.sysfs, "write", write)
    r = book.rescan_dgpu(sleep=lambda s: None)
    assert r["result"] == "loaded"
    assert (root / ("sys/bus/pci/devices/0000:02:00.0/power/control")).read_text() == "on"
    assert (root / "sys/bus/pci/drivers/nvidia/bind").read_text() == "0000:02:00.0"


def test_a_gpu_that_will_not_bind_is_taken_off_the_bus_and_found_again_or_reported(root, monkeypatch):
    from conftest import put as _put
    from surface_companion.hw import book
    gpu_world(root)
    _put(root, "/sys/module/nvidia/initstate", "live")
    _put(root, "/sys/bus/pci/devices/0000:02:00.0/remove", "")
    _put(root, "/sys/bus/pci/rescan", "")
    monkeypatch.setattr(book, "state", lambda: {"dtx": True, "base_attached": True})
    monkeypatch.setattr(book, "_evidence", lambda: ["lspci: x"])
    logs = []
    r = book.rescan_dgpu(logs.append, sleep=lambda s: None)
    assert r["result"] == "present" and "will not take it" in r["message"] and "lspci: x" in r["message"]
    assert (root / "sys/bus/pci/devices/0000:02:00.0/remove").read_text() == "1"
    assert (root / "sys/bus/pci/rescan").read_text() == "1"


def test_a_python_program_holding_the_gpu_is_named_by_its_module(root, monkeypatch):
    from conftest import put as _put
    from surface_companion.hw import book
    gpu_world(root)
    d = root / "sys/bus/pci/devices/0000:02:00.0/drm/renderD129"
    d.mkdir(parents=True)
    monkeypatch.setattr(book, "HOLD_RECHECK", 0)
    for pid, comm, cmd in ((1702, "python3", "python3\0-m\0surface_companion\0--hidden\0"),
                           (1800, "python3", "python3\0/usr/bin/some-tool.py\0"), (1900, "blender", "blender\0")):
        _put(root, f"/proc/{pid}/comm", comm)
        _put(root, f"/proc/{pid}/cmdline", cmd)
        (root / f"proc/{pid}/fd").mkdir(parents=True, exist_ok=True)
        (root / f"proc/{pid}/fd/3").symlink_to("/dev/dri/renderD129")
    names = {u["pid"]: u["comm"] for u in book.dgpu_users()}
    assert names == {1702: "Surface Companion window or service", 1800: "some-tool", 1900: "blender"}


def test_sleep_report_keeps_the_last_sleep_lines_of_the_previous_boot(root, monkeypatch):
    import subprocess as sp
    from conftest import put as _put
    from surface_companion import sysfs as _sysfs
    from surface_companion.hw import sleep
    _put(root, "/sys/kernel/security/lockdown", "none [integrity] confidentiality\n")
    _put(root, "/sys/power/state", "freeze mem disk\n")
    _put(root, "/proc/cmdline", "root=/dev/x ro quiet resume=UUID=abc resume_offset=12\n")
    lines = "\n".join(f"[ {i}.0] kernel: noise {i}" for i in range(40)) + \
        "\n[ 99.0] kernel: PM: suspend entry (s2idle)\n[ 99.5] kernel: nvidia 0000:02:00.0: runtime resume failed\n"
    monkeypatch.setattr(_sysfs, "run", lambda argv, **k: sp.CompletedProcess(argv, 0, lines, ""))
    r = sleep.report()
    assert "[integrity]" in r["lockdown"] and r["resume"] == "resume=UUID=abc"
    assert r["previous_boot"][-1].endswith("runtime resume failed") and len(r["previous_boot"]) == 2


def test_a_program_that_only_has_the_gpu_open_blocks_the_detach(root, monkeypatch):
    from conftest import put as _put
    from surface_companion.hw import book
    monkeypatch.setattr(book, "HOLD_RECHECK", 0)
    gpu_world(root)
    (root / "sys/bus/pci/devices/0000:02:00.0/drm/renderD129").mkdir(parents=True)
    for pid, comm in ((1718, "osk-main"), (2000, "blender")):
        _put(root, f"/proc/{pid}/comm", comm)
        (root / f"proc/{pid}/fd").mkdir(parents=True, exist_ok=True)
        (root / f"proc/{pid}/fd/3").symlink_to("/dev/dri/renderD129")
    assert [u["pid"] for u in book.dgpu_users()] == [1718, 2000]           # drawing or not, each one blocks


def test_a_mapped_gpu_counts_and_a_program_gone_a_moment_later_does_not(root, monkeypatch):
    from conftest import put as _put
    from surface_companion.hw import book
    gpu_world(root)
    _put(root, "/proc/300/comm", "cuda-job")
    (root / "proc/300/fd").mkdir(parents=True)
    _put(root, "/proc/300/maps", "7f00-7f01 rw-s 00000000 00:06 512   /dev/nvidia0\n"
                                 "7f02-7f03 r--p 00000000 08:01 9     /usr/lib/libnvidia-ml.so\n")
    _put(root, "/proc/301/comm", "nvidia-smi")
    (root / "proc/301/fd").mkdir(parents=True)
    (root / "proc/301/fd/3").symlink_to("/dev/nvidiactl")
    monkeypatch.setattr(book.time, "sleep", lambda _: (root / "proc/301/fd/3").unlink())    # it finishes meanwhile
    assert book.dgpu_users() == [{"pid": 300, "comm": "cuda-job", "node": "/dev/nvidia0"}]


def test_a_failed_gpu_recovery_is_remembered_and_a_good_one_is_not(root, monkeypatch):
    from surface_companion import records
    from surface_companion.hw import book
    monkeypatch.setattr(book, "state", lambda: {"dtx": True, "base_attached": True})
    monkeypatch.setattr(book, "_evidence", lambda: ["lspci: no NVIDIA device on the PCI bus"])
    gpu_world(root, present=False)
    (root / "sys/bus/pci").mkdir(parents=True, exist_ok=True)
    (root / "sys/bus/pci/rescan").write_text("")
    r = book.rescan_dgpu(sleep=lambda s: None)
    assert r["result"] == "missing"
    rec = records.load(book.GPU_RECORD)
    assert rec["result"] == "missing" and "no NVIDIA device" in rec["message"]
    records.save(book.GPU_RECORD, {"result": "kept"})
    gpu_world(root)                                              # back on the bus, with a driver
    d = root / "sys/bus/pci/devices/0000:02:00.0"
    (root / "sys/bus/pci/drivers/nvidia").mkdir(parents=True)
    (d / "driver").symlink_to(root / "sys/bus/pci/drivers/nvidia")
    assert book.rescan_dgpu(sleep=lambda s: None)["result"] == "present"
    assert records.load(book.GPU_RECORD) == {"result": "kept"}     # a healthy GPU does not overwrite the evidence
