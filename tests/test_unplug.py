"""Surface Book: the NVIDIA GPU is taken off the bus before the latch opens, and brought back afterwards."""
import os
import shutil
import subprocess
import threading
import time

import pytest

from conftest import put
from surface_companion import actionlog, sysfs, watcher
from surface_companion.hw import book, unplug
from surface_companion.pkg import planner

GPU, AUDIO = "0000:02:00.0", "0000:02:00.1"
DEVICES = "sys/bus/pci/devices"
PERSISTENCED = "nvidia-persistenced.service"
STUCK = "NVRM: Attempting to remove device 0000:02:00.0 with non-zero usage count!"
UNSTUCK = "NVRM: Continuing with GPU removal for device 0000:02:00.0"


class FakeBook:
    """A Surface Book 2 as far as the app can tell: the GPU on the bus, latch, base, services and kernel log."""

    def __init__(self, root, monkeypatch, driver="nvidia"):
        self.root, self.driver = root, driver
        self.latch, self.base = "closed", True
        self.kernel, self.active, self.writes, self.removed = ["usb 1-4: new device"], set(), [], []
        self.waiting, self.findable = False, True
        self.plug()
        (root / "sys/module/nvidia").mkdir(parents=True)
        monkeypatch.setattr(book, "state", self.state)
        monkeypatch.setattr(book, "write_blocking", self.write_blocking)
        monkeypatch.setattr(book, "HOLD_RECHECK", 0)
        monkeypatch.setattr(sysfs, "write", self.write)
        monkeypatch.setattr(sysfs, "run", self.run)
        monkeypatch.setattr(sysfs, "have", lambda c: c == "modprobe")
        monkeypatch.setattr(actionlog, "record", lambda *a: None)
        monkeypatch.setattr(planner, "active_session_users", lambda: [])

    def plug(self):
        for address, cls in ((GPU, "0x030200"), (AUDIO, "0x040300")):
            d = self.root / DEVICES / address
            (d / "power").mkdir(parents=True, exist_ok=True)
            for name, value in (("vendor", "0x10de"), ("class", cls), ("power/control", "auto")):
                (d / name).write_text(value)
        link = self.root / DEVICES / GPU / "driver"
        if self.driver and not link.is_symlink():
            drv = self.root / "sys/bus/pci/drivers" / self.driver
            drv.mkdir(parents=True, exist_ok=True)
            link.symlink_to(drv)

    @property
    def on_bus(self):
        return (self.root / DEVICES / GPU).exists()

    def holder(self, pid, comm, node="/dev/nvidia0"):
        p = self.root / f"proc/{pid}"
        (p / "fd").mkdir(parents=True)
        (p / "comm").write_text(comm + "\n")
        (p / "fd/3").symlink_to(node)

    def close(self, pid):
        shutil.rmtree(self.root / f"proc/{pid}")

    def state(self):
        return {"dtx": True, "dgpu": book.dgpu(), "mode": "laptop", "latch": self.latch, "base_attached": self.base}

    def write_blocking(self, path, value, timeout):
        address = path.split("/")[-2]
        self.removed.append(address)
        if self.waiting and address == GPU:
            (self.root / DEVICES / GPU / "driver").unlink()       # the kernel drops this link first, then waits
            return "waiting"
        shutil.rmtree(self.root / DEVICES / address)
        return "ok"

    def write(self, path, value):
        self.writes.append((str(path), str(value)))
        if str(path).endswith("surface_hotplug/bind"):
            self.findable = True
        if str(path) == book.PCI_RESCAN and self.base and self.findable:
            self.plug()

    def run(self, argv, timeout=10, **kw):
        out = ""
        if argv[:2] == ["systemctl", "is-active"]:
            out = "active\n" if argv[2] in self.active else "inactive\n"
        elif argv[:2] == ["systemctl", "stop"]:
            self.active.discard(argv[-1])
        elif argv[:2] == ["systemctl", "start"]:
            self.active.add(argv[-1])
        elif argv[0] == "dmesg":
            out = "\n".join(self.kernel) + "\n"
        return subprocess.CompletedProcess(argv, 0, out, "")


@pytest.fixture
def sb2(root, monkeypatch):
    return FakeBook(root, monkeypatch)


def no_sleep(_):
    pass


def later(monkeypatch, seconds):
    real = time.monotonic
    monkeypatch.setattr(unplug.time, "monotonic", lambda: real() + seconds)


# ---------------------------------------------------------------- before the latch opens

def test_release_takes_the_gpu_off_the_bus_and_stops_what_holds_it_for_itself(sb2):
    sb2.active = {PERSISTENCED}
    assert unplug.release()["result"] == "released"
    assert not sb2.on_bus and sb2.removed == [AUDIO, GPU]                    # the graphics function goes last
    assert PERSISTENCED not in sb2.active
    assert unplug.released()["services"] == [PERSISTENCED]


def test_a_program_with_the_gpu_open_keeps_everything_as_it_was(sb2):
    sb2.active = {PERSISTENCED}
    sb2.holder(41, "game")
    res = unplug.release()
    assert res["result"] == "busy" and "game (pid 41)" in res["message"]
    assert sb2.on_bus and not sb2.removed and unplug.released() is None
    assert PERSISTENCED in sb2.active


@pytest.mark.parametrize("driver", ["nouveau", None])
def test_release_leaves_other_drivers_alone(root, monkeypatch, driver):
    sb2 = FakeBook(root, monkeypatch, driver=driver)
    assert unplug.release()["result"] == "nothing" and sb2.on_bus and not sb2.removed


def test_a_driver_that_will_not_let_go_keeps_the_screen_locked(sb2):
    sb2.waiting = True
    res = unplug.release()
    assert res["result"] == "stuck" and sb2.on_bus
    assert unplug.released() is not None                                     # so that it gets brought back later
    assert unplug.release()["result"] == "stuck"                             # pressing again changes nothing
    assert unplug.restore(sleep=no_sleep)["result"] == "stuck" and not sb2.writes
    shutil.rmtree(sb2.root / DEVICES / GPU)                                  # the program closed: removal finishes
    assert unplug.restore(sleep=no_sleep)["result"] == "rescued" and unplug.released() is None


def test_nothing_touches_a_driver_that_is_already_waiting(sb2):
    sb2.kernel.append(STUCK)
    sb2.holder(41, "game")
    assert unplug.release()["result"] == "stuck" and not sb2.removed
    res = unplug.restore(sleep=no_sleep)
    assert res["result"] == "stuck" and "Close game (pid 41)" in res["message"]
    assert not sb2.writes                                                    # a write would hang in the kernel too
    sb2.kernel.append(UNSTUCK)
    assert unplug.restore(sleep=no_sleep)["result"] == "present"


def test_a_write_the_kernel_sits_on_does_not_hold_up_the_caller(root):
    (root / "sys").mkdir()
    os.mkfifo(root / "sys/remove")                    # opening it for writing blocks until somebody reads
    started = time.monotonic()
    assert book.write_blocking("/sys/remove", 1, 0.5) == "waiting"
    assert time.monotonic() - started < 5
    assert (root / "sys/remove").read_text() == "1"   # and lets the waiting writer finish
    assert book.write_blocking("/sys/file", 1, 5) == "ok" and (root / "sys/file").read_text() == "1"
    assert book.write_blocking("/no/such/folder/file", 1, 5) == "failed"


# ---------------------------------------------------------------- bringing it back

def test_restore_brings_the_gpu_back_and_restarts_what_was_stopped(sb2):
    sb2.active = {PERSISTENCED}
    unplug.release()
    assert unplug.restore(sleep=no_sleep)["result"] == "rescued"
    assert sb2.on_bus and unplug.released() is None and PERSISTENCED in sb2.active


def test_restore_waits_while_the_base_is_off(sb2):
    unplug.release()
    sb2.base = False
    assert unplug.restore(sleep=no_sleep)["result"] == "detached"
    assert unplug.released() is not None and not sb2.on_bus


def test_the_hot_plug_signal_is_sent_again_when_a_rescan_finds_nothing(sb2):
    (sb2.root / "sys/bus/platform/drivers/surface_hotplug/MSHW0153:00").mkdir(parents=True)
    unplug.release()
    sb2.findable = False
    assert unplug.restore(sleep=no_sleep)["result"] == "rescued"
    assert (f"{book.HOTPLUG_DRIVER}/unbind", "MSHW0153:00") in sb2.writes
    assert (f"{book.HOTPLUG_DRIVER}/bind", "MSHW0153:00") in sb2.writes


# ---------------------------------------------------------------- the background services

def test_it_is_never_put_back_in_the_middle_of_a_detach(sb2, monkeypatch):
    unplug.release()
    assert unplug.recover(sleep=no_sleep)["result"] == "detaching"           # the handler may still be running
    sb2.latch = "opened"
    later(monkeypatch, 600)
    assert unplug.recover(sleep=no_sleep)["result"] == "detaching"           # the screen may be pulled any moment
    assert not sb2.on_bus and not sb2.writes


def test_it_is_brought_back_once_the_screen_is_on_again(sb2):
    unplug.release()
    sb2.latch, sb2.base = "opened", False
    assert unplug.recover(sleep=no_sleep)["result"] == "detaching"
    sb2.latch, sb2.base = "closed", True
    assert unplug.recover(sleep=no_sleep)["result"] == "rescued" and sb2.on_bus


def test_a_detach_that_never_happened_is_undone(sb2, monkeypatch):
    unplug.release()
    later(monkeypatch, unplug.SETTLE_AFTER + 1)
    assert unplug.recover(sleep=no_sleep)["result"] == "rescued" and sb2.on_bus


def test_recovery_that_starts_while_a_release_is_running_waits_for_it(sb2, monkeypatch):
    """The detach daemon's log lines can set the watch service off before the handler has finished."""
    real, results = book.dgpu_users, []
    worker = threading.Thread(target=lambda: results.append(unplug.recover(sleep=no_sleep)["result"]))

    def while_releasing():
        worker.start()
        worker.join(0.3)
        assert worker.is_alive()                              # held back until the release is done
        return real()
    monkeypatch.setattr(book, "dgpu_users", while_releasing)
    assert unplug.release()["result"] == "released"
    worker.join(20)
    assert results == ["detaching"] and not sb2.on_bus


def test_a_second_press_starts_the_waiting_time_again(sb2, monkeypatch):
    unplug.release()
    later(monkeypatch, unplug.SETTLE_AFTER - 1)
    assert unplug.release()["result"] == "released"
    assert unplug.recover(sleep=no_sleep)["result"] == "detaching" and not sb2.on_bus


def test_one_notification_when_both_services_find_the_gpu_missing(sb2, monkeypatch):
    shown = []
    monkeypatch.setattr(watcher, "_show", lambda title, body, **k: shown.append(title))
    watcher._tell_how_it_went({"result": "missing", "message": "gone"})
    watcher._tell_how_it_went({"result": "missing", "message": "gone"})
    assert len(shown) == 1


def test_the_service_undoes_an_abandoned_release(sb2, monkeypatch):
    from surface_companion.daemon import service
    daemon = object.__new__(service.Daemon)
    unplug.release()
    daemon._mind_gpu()
    daemon._gpu_thread.join(20)
    assert not sb2.on_bus                                    # too soon: the screen may still come off
    later(monkeypatch, unplug.SETTLE_AFTER + 1)
    daemon._mind_gpu()
    daemon._gpu_thread.join(20)
    assert sb2.on_bus and unplug.released() is None


def test_no_warning_about_a_gpu_that_was_taken_off_on_purpose():
    told, gone = [], []
    watch = watcher.Watch("0000:00:1c.4", told.append, expected=lambda: True, removed=lambda: gone.append(True))
    assert not watch.line("pcieport 0000:00:1c.4: pciehp: Slot(4): Card not present")
    assert not told and gone
    assert watch.line("NVRM: GPU 0000:02:00.0: GPU has fallen off the bus.")          # still worth saying


# ---------------------------------------------------------------- the app's button and commands

def latch(monkeypatch, sb2, fail=False):
    put(sb2.root, book.DTX, "")
    calls = []

    def ioctl(fd, req, *a):
        calls.append(req)
        if fail:
            raise OSError("no answer")
    monkeypatch.setattr(book.fcntl, "ioctl", ioctl)
    return calls


def test_the_app_button_releases_the_gpu_itself_only_when_no_handler_will(sb2, monkeypatch):
    calls = latch(monkeypatch, sb2)
    monkeypatch.setattr(unplug, "handled_by_daemon", lambda: True)
    book.detach()
    assert sb2.on_bus and calls == [book.LATCH_REQUEST]
    monkeypatch.setattr(unplug, "handled_by_daemon", lambda: False)
    book.detach()
    assert not sb2.on_bus and len(calls) == 2


def test_the_app_button_puts_the_gpu_back_if_the_latch_cannot_be_asked(sb2, monkeypatch):
    latch(monkeypatch, sb2, fail=True)
    monkeypatch.setattr(unplug, "handled_by_daemon", lambda: False)
    with pytest.raises(OSError):
        book.detach()
    assert sb2.on_bus and unplug.released() is None


def test_the_daemon_handles_it_only_with_our_handler_set_and_running(sb2):
    put(sb2.root, unplug.DTX_CONF, '[handler.detach]\nexec = "./detach.sh"\n')
    sb2.active = {unplug.DTX_DAEMON}
    assert not unplug.handled_by_daemon()
    put(sb2.root, unplug.DTX_CONF, '[handler.detach]\nexec = "./surface-companion-detach.sh"  # Surface Companion\n')
    assert unplug.handled_by_daemon()
    sb2.active = set()
    assert not unplug.handled_by_daemon()


def test_the_handler_command_says_whether_to_stay_locked(sb2, monkeypatch):
    from surface_companion.daemon import service
    told = []
    monkeypatch.setattr(watcher, "_show", lambda title, body, **k: told.append((title, body)))
    sb2.holder(41, "game")
    assert service.main(["--dgpu-release"]) == 1 and sb2.on_bus
    assert told[-1][0] == "The screen stays locked" and "Close game (pid 41) first" in told[-1][1]
    sb2.close(41)
    assert service.main(["--dgpu-release"]) == 0 and not sb2.on_bus
    assert service.main(["--dgpu-restore"]) == 0 and sb2.on_bus


def test_a_fault_in_the_handler_command_does_not_lock_the_screen_for_good(sb2, monkeypatch):
    from surface_companion.daemon import service

    def broken(*a, **k):
        raise KeyError("oops")
    monkeypatch.setattr(unplug, "release", broken)
    monkeypatch.setattr(unplug, "restore", lambda *a, **k: None)
    assert service.main(["--dgpu-release"]) == 2                              # the script only stays locked on 1


# ---------------------------------------------------------------- a driver that is already stuck

def test_the_window_is_told_who_a_waiting_driver_is_waiting_for(sb2):
    assert unplug.stuck_info() is None                        # a GPU with a driver is not stuck
    (sb2.root / DEVICES / GPU / "driver").unlink()
    sb2.holder(41, "game")
    assert unplug.stuck_info() is None                        # having no driver is not enough
    sb2.kernel.append(STUCK)
    assert [u["pid"] for u in unplug.stuck_info()["holders"]] == [41]


def test_closing_the_holders_never_closes_the_desktop(sb2):
    sb2.holder(41, "game")
    sb2.holder(42, "kwin_wayland")
    sb2.holder(43, "Xwayland")
    asked = []

    def kill(pid, sig):
        asked.append(pid)
        sb2.close(pid)
    res = unplug.close_holders(sleep=no_sleep, kill=kill)
    assert asked == [41] and [u["pid"] for u in res["closed"]] == [41]
    assert [u["comm"] for u in res["left"]] == ["kwin_wayland", "Xwayland"]


def test_the_report_and_self_test_say_the_driver_is_waiting(sb2):
    from surface_companion import diag, systemtest
    sb2.kernel.append(STUCK)
    (sb2.root / DEVICES / GPU / "driver").unlink()
    text = diag._detach_part()
    assert "driver waiting on a removed GPU: yes" in text and "GPU off the bus for a detach: no" in text
    r = systemtest.c_dgpu(None)
    assert r["status"] == "fail" and r["goto"] == "book"


def test_the_book_page_offers_to_close_what_a_stuck_driver_waits_for(root, monkeypatch):
    from test_ui import _base_state, _win
    from surface_companion.ui import pages
    app, w, saved = _win(monkeypatch)
    page = w.pages["book"]
    base = _base_state(device={"model": "Surface Book 2", "family": "book", "kernel": "k", "is_surface": True,
                               "has_dtx": True, "surface_kernel": True, "cpu_vendor": "intel"})
    bk = {"dtx": True, "mode": "laptop", "latch": "closed", "base_attached": True,
          "dgpu": {"driver": None, "power_state": "D0", "runtime_status": "active", "power_control": "auto"}}
    page.update_state(dict(base, book=bk))
    assert not page.gpu_missing.isHidden() and page.stuck_btn.isHidden()
    page._got_stuck({"holders": [{"pid": 41, "comm": "game", "node": "/dev/nvidia0"}]})
    assert not page.stuck_btn.isHidden() and "game (pid 41)" in page.stuck_text.text()
    asked, jobs = [], []
    monkeypatch.setattr(pages, "confirm", lambda *a, **k: asked.append(a) or True)
    monkeypatch.setattr(w, "run_job", lambda title, action, args, on_done=None: jobs.append(action))
    page.stuck_btn.click()
    assert "game (pid 41)" in asked[0][3] and jobs == ["close_dgpu_holders"]
    page.update_state(dict(base, book=dict(bk, released=True)))          # off the bus on purpose: nothing is missing
    assert page.gpu_missing.isHidden() and "disconnected so the screen can come off" in page.detail.text()
    w.close()
