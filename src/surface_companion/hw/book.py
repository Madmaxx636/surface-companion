"""Surface Book: clipboard detach (DTX) and the discrete GPU."""
from __future__ import annotations

import fcntl
import os
import struct
import subprocess
import time

from .. import records, sysfs

DTX = "/dev/surface/dtx"
_MODES = {0: "tablet", 1: "laptop", 2: "studio"}
_LATCH = {0: "closed", 1: "opened"}


def _ioc(direction: int, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (0xA5 << 8) | nr


IOC_NONE, IOC_READ = 0, 2
LATCH_REQUEST = _ioc(IOC_NONE, 0x25, 0)
GET_DEVICE_MODE = _ioc(IOC_READ, 0x2A, 2)
GET_LATCH_STATUS = _ioc(IOC_READ, 0x2B, 2)
GET_BASE_INFO = _ioc(IOC_READ, 0x29, 4)


def _open(flags=os.O_RDWR):
    return os.open(sysfs.p(DTX), flags)


def _read_u16(fd, req) -> int:
    buf = bytearray(2)
    fcntl.ioctl(fd, req, buf, True)
    return struct.unpack("<H", buf)[0]


def dgpu() -> dict | None:
    for d in sysfs.glob("/sys/bus/pci/devices/*"):
        cls = sysfs.read(d / "class", "") or ""
        if sysfs.read(d / "vendor") == "0x10de" and cls.startswith("0x03"):
            drv = d / "driver"
            return {
                "address": d.name,
                "device_id": sysfs.read_int(d / "device"),        # PCI device id, e.g. 0x1c8d (Pascal) or 0x2191 (Turing)
                "driver": os.path.basename(os.path.realpath(sysfs.p(drv))) if sysfs.p(drv).exists() else None,
                "power_state": sysfs.read(d / "power_state"),
                "runtime_status": sysfs.read(d / "power/runtime_status"),
                "power_control": sysfs.read(d / "power/control"),
            }
    return None


BASE_DETACHED, BASE_ATTACHED, DETACH_NOT_FEASIBLE = 0x0000, 0x0001, 0x1001


def _attached(code: int) -> bool | None:
    """From the DTX base state. "Detach not feasible" still means a base is there (the clipboard battery is too low to
    let go of it); the older reading treated that as no base. Codes the kernel has not defined are unknown."""
    if code in (BASE_ATTACHED, DETACH_NOT_FEASIBLE):
        return True
    return False if code == BASE_DETACHED else None


def device_mode() -> str | None:
    """"laptop", "tablet" or "studio" from the detach system, and nothing else: cheap enough to ask every second or two,
    and it leaves the discrete GPU alone."""
    if not sysfs.p(DTX).exists():
        return None
    try:
        fd = _open(os.O_RDONLY)
        try:
            return _MODES.get(_read_u16(fd, GET_DEVICE_MODE))
        finally:
            os.close(fd)
    except OSError:
        return None


def state() -> dict:
    if not sysfs.p(DTX).exists():
        return {"dtx": False, "dgpu": dgpu()}
    out = {"dtx": True, "dgpu": dgpu(), "mode": None, "latch": None, "base_attached": None}
    try:
        fd = _open(os.O_RDONLY)
        try:
            out["mode"] = _MODES.get(_read_u16(fd, GET_DEVICE_MODE))
            out["latch"] = _LATCH.get(_read_u16(fd, GET_LATCH_STATUS))
            buf = bytearray(4)
            fcntl.ioctl(fd, GET_BASE_INFO, buf, True)
            out["base_attached"] = _attached(struct.unpack("<HH", buf)[0])
        finally:
            os.close(fd)
    except OSError as e:
        out["error"] = str(e)
    return out


def _dgpu_render_nodes(address: str) -> set[str]:
    """/dev/dri/renderD* nodes that belong to the PCI device at `address`."""
    return {f"/dev/dri/{d.name}" for d in sysfs.glob(f"/sys/bus/pci/devices/{address}/drm/renderD*")}


def _name(proc, comm: str) -> str:
    """A name people recognise: "python3" tells nobody anything, so a Python program is named after its module or
    script (Surface Companion's own window and service say so)."""
    if not comm.startswith("python"):
        return comm
    raw = sysfs.read(proc / "cmdline", "") or ""
    args = [a for a in raw.split("\0") if a]
    target = ""
    if "-m" in args and args.index("-m") + 1 < len(args):
        target = args[args.index("-m") + 1]
    else:
        target = next((os.path.basename(a) for a in args[1:] if not a.startswith("-")), "")
    if target.startswith("surface_companion") or target.startswith("surface-companion"):
        return "Surface Companion window or service"
    return target.removesuffix(".py") or comm


HOLD_RECHECK = 1.0      # seconds: something gone again by then (a one-off nvidia-smi) is no reason to refuse


def _holds(proc, wanted: set[str]) -> str | None:
    """The NVIDIA device this process has open or mapped, or None. OSError when it may not be looked into."""
    def ours(path: str) -> bool:
        path = path.removesuffix(" (deleted)")
        return path in wanted or path.startswith("/dev/nvidia")

    fds = os.listdir(sysfs.p(proc / "fd"))
    for fd in sorted(fds, key=lambda n: (not n.isdigit(), int(n) if n.isdigit() else 0, n)):    # stable order
        try:
            target = os.readlink(sysfs.p(proc / "fd" / fd))
        except OSError:
            continue
        if ours(target):
            return target
    for line in (sysfs.read(proc / "maps", "") or "").splitlines():     # a mapping holds a device like an open file
        parts = line.split(None, 5)
        if len(parts) == 6 and ours(parts[5]):
            return parts[5]
    return None


def _holders(wanted: set[str]) -> list[dict]:
    found = []
    for proc in sysfs.glob("/proc/[0-9]*"):
        try:
            node = _holds(proc, wanted)
        except OSError:                                    # permission denied, or the process just exited
            continue
        if node:
            found.append({"pid": int(proc.name), "comm": _name(proc, sysfs.read(proc / "comm", "?") or "?"), "node": node})
    return sorted(found, key=lambda u: u["pid"])


def nvidia_holders() -> list[dict]:
    """Processes with a /dev/nvidia* node open or mapped, asked without touching the GPU itself (it may be half gone)."""
    return _holders(set())


def describe_users(users: list[dict]) -> str:
    names = ", ".join(f"{u['comm']} (pid {u['pid']})" for u in users[:8])
    return names + (" and more" if len(users) > 8 else "")


def dgpu_users() -> list[dict]:
    """Processes that hold the discrete GPU: its render node or any /dev/nvidia* node, open or mapped.

    Each one is a reason not to detach, whether or not it is drawing with the GPU. If the base comes off while a
    program holds it, NVIDIA's driver waits for that program to let go ("Attempting to remove device ... with
    non-zero usage count!") and the GPU stays missing until a restart. Card nodes are not counted: the compositor
    and logind hold every GPU's, and are told to let go because the driver unplugs the display device before it
    starts waiting.

    Reads /proc/<pid>/fd, so it only sees every process when run as root (the service does); processes it is not
    allowed to look into are skipped quietly. Each entry is {"pid", "comm", "node"}.
    """
    g = dgpu()
    if not g:
        return []
    wanted = _dgpu_render_nodes(g["address"])
    found = _holders(wanted)
    if found:
        time.sleep(HOLD_RECHECK)
        still = {u["pid"] for u in _holders(wanted)}
        found = [u for u in found if u["pid"] in still]
    return found


DETACH_ANYWAY = "/run/surface-companion/detach-anyway"      # read by the detach handler (fixes/dgpu.GUARD_BODY)


def _tell_the_guard(anyway: bool) -> None:
    """This request runs the same detach handler as the hardware button, which would refuse again. Leave it a note
    when "Detach anyway" was chosen; it counts for a minute and is removed once used."""
    try:
        flag = sysfs.p(DETACH_ANYWAY)
        if anyway:
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.write_text("")
        else:
            flag.unlink(missing_ok=True)
    except OSError:
        pass


def detach(force: bool = False) -> None:
    """Ask the embedded controller to release the clipboard latch.

    Refuses while programs hold the discrete GPU (it would stay missing until a restart) unless `force` is set. The GPU
    is then taken off the bus before the latch can open (hw/unplug.py): by the detach daemon's handler where that is set
    up, and here where it is not.
    """
    from . import unplug
    st = state()
    if st.get("mode") == "tablet":
        raise RuntimeError("The screen is already detached")
    released = False
    if not force:
        users = dgpu_users()
        if users:
            raise RuntimeError(f"The NVIDIA GPU is open in {describe_users(users)}. Close them first: if the base comes "
                               "off now, the GPU stays missing until you restart.")
        if not unplug.handled_by_daemon():
            res = unplug.release()
            if res["result"] in ("busy", "stuck"):
                raise RuntimeError(f"{res['message']} The screen stays locked.")
            released = res["result"] == "released"
    _tell_the_guard(force)
    try:
        fd = _open()
        try:
            fcntl.ioctl(fd, LATCH_REQUEST)
        finally:
            os.close(fd)
    except OSError:
        if released:
            unplug.restore()
        raise


def dgpu_always_on() -> bool | None:
    """Whether the discrete GPU is kept powered; None when there is no GPU (base detached, or none)."""
    g = dgpu()
    if not g:
        return None
    control = sysfs.read(f"/sys/bus/pci/devices/{g['address']}/power/control")
    return None if control is None else control == "on"


def set_dgpu_power(always_on: bool) -> None:
    g = dgpu()
    if not g:
        raise RuntimeError("No discrete GPU found")
    sysfs.write(f"/sys/bus/pci/devices/{g['address']}/power/control", "on" if always_on else "auto")


# ------------------------------------------------------------------ the GPU after the keyboard base is put back

PCI_RESCAN = "/sys/bus/pci/rescan"


def _evidence() -> list[str]:
    """What to read when the GPU still is not there: the bus as the kernel sees it and the last relevant kernel lines."""
    lines = []
    r = sysfs.run(["lspci", "-nn"], timeout=15)
    found = [ln for ln in r.stdout.splitlines() if "nvidia" in ln.lower() or "10de" in ln.lower()]
    lines.append("lspci: " + (" | ".join(found) if found else "no NVIDIA device on the PCI bus"))
    for argv in (["dmesg", "--notime"], ["journalctl", "-k", "-b", "--no-pager", "-o", "cat"]):
        r = sysfs.run(argv, timeout=20)
        if r.returncode == 0 and r.stdout.strip():
            keep = [ln for ln in r.stdout.splitlines() if any(k in ln.lower() for k in ("pciehp", "nvrm", "nvidia", "hotplug"))]
            lines += ["kernel: " + ln for ln in keep[-12:]] or ["kernel: no PCI hotplug or NVIDIA lines this boot"]
            break
    return lines


def stuck() -> bool:
    """Whether NVIDIA's driver is waiting, right now, for programs to let go of a GPU that is being removed. Anything
    that asks the bus or that device for something then blocks inside the kernel as well."""
    for argv in (["dmesg", "--notime"], ["journalctl", "-k", "-b", "--no-pager", "-o", "cat"]):
        r = sysfs.run(argv, timeout=20)
        if r.returncode == 0 and r.stdout.strip():
            waiting = False
            for line in r.stdout.splitlines():
                if "NVRM" not in line:
                    continue
                if "with non-zero usage count" in line:
                    waiting = True
                elif "Continuing with GPU removal" in line or "Failed removal of device" in line:
                    waiting = False
            return waiting
    return False


def stuck_message() -> str:
    names = describe_users(nvidia_holders())
    return ("NVIDIA's driver is waiting for the GPU to be let go, and nothing can set it up again until it has been. " +
            (f"Close {names}. " if names else "") + "If that doesn't help, restart the computer.")


def write_blocking(path: str, value, timeout: float) -> str:
    """Write to a sysfs file where the kernel may wait for as long as a driver likes. A process of its own does the
    writing, so the caller is never stuck with it. Returns "ok", "failed", or "waiting" (not done after `timeout`)."""
    try:
        child = subprocess.Popen(["/bin/sh", "-c", 'printf %s "$1" > "$2"', "sh", str(value), str(sysfs.p(path))],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        return "ok" if child.wait(timeout=timeout) == 0 else "failed"
    except subprocess.TimeoutExpired:
        return "waiting"
    except OSError:
        return "failed"


HOTPLUG_DRIVER = "/sys/bus/platform/drivers/surface_hotplug"


def _resignal_hotplug(log) -> bool:
    """Have surface_hotplug tell the firmware again what is attached. Binding it to the device does that, and the
    firmware answers by having the GPU's slot looked at."""
    done = False
    for dev in sysfs.glob(f"{HOTPLUG_DRIVER}/MSHW0153:*"):
        log("re-sending the Surface hot-plug signal")
        try:
            sysfs.write(f"{HOTPLUG_DRIVER}/unbind", dev.name)
            sysfs.write(f"{HOTPLUG_DRIVER}/bind", dev.name)
            done = True
        except OSError as e:
            log(f"that did not work: {e}")
    return done


def _bind_dgpu(g: dict, log, sleep) -> dict:
    """The chip is on the bus and the NVIDIA module is loaded, but nothing drives the chip (nvidia-smi: "No devices
    found"). That is what a GPU that came back after the module was already loaded looks like. Wake it, ask the NVIDIA
    driver to take it, and if it still will not, take the idle chip off the bus and let the bus find it again."""
    addr = g["address"]
    dev = f"/sys/bus/pci/devices/{addr}"
    err = ""
    log("the GPU is there and the nvidia module is loaded, but nothing drives the GPU: waking it and binding the driver")
    try:
        sysfs.write(f"{dev}/power/control", "on")
    except OSError:
        pass
    sleep(1)
    try:
        sysfs.write("/sys/bus/pci/drivers/nvidia/bind", addr)
    except OSError as e:
        err = str(e)
    sleep(1)
    g = dgpu() or g
    if g["driver"]:
        return {"result": "loaded", "message": f"The GPU had no driver. It now uses {g['driver']}."}
    log("it would not bind: taking the idle GPU off the bus and asking the bus to find it again")
    try:
        sysfs.write(f"{dev}/remove", 1)
        sleep(1)
        sysfs.write(PCI_RESCAN, 1)
    except OSError as e:
        err = err or str(e)
    sleep(3)
    g = dgpu()
    if g and g["driver"]:
        return {"result": "rescued", "message": f"The GPU was taken off the bus and found again. It now uses {g['driver']}."}
    return {"result": "present", "message": "The GPU is on the PCI bus but the NVIDIA driver will not take it" +
            (f" ({err})" if err else "") + ". Restarting is the reliable way to bring it back.\n" +
            "\n".join(_evidence())}


GPU_RECORD = "gpu-recovery.json"


def rescan_dgpu(log=lambda line: None, sleep=time.sleep, settle: float = 0.0) -> dict:
    """`_rescan_dgpu`, keeping a record of what it saw when the GPU still is not usable, for the diagnostic report."""
    res = _rescan_dgpu(log, sleep, settle)
    if res["result"] != "detached":
        g = dgpu()
        if res["result"] in ("missing", "unknown") or not g or not g["driver"]:
            records.save(GPU_RECORD, {"t": int(time.time()), "result": res["result"], "message": res["message"]})
    return res


def _rescan_dgpu(log, sleep, settle: float) -> dict:
    """Make the NVIDIA GPU show up again after the keyboard base was re-attached.

    Returns {"result": present | rescued | loaded | missing | detached | stuck | unknown, "message": str}. It asks the
    PCI bus to look again, has the Surface hot-plug signal sent again if that finds nothing, and loads or binds the
    NVIDIA driver if the chip is back but nothing drives it. A driver still waiting on the old GPU is left alone.
    """
    sleep(settle)
    st = state()
    if st.get("dtx") and st.get("base_attached") is False:
        return {"result": "detached", "message": "The keyboard base is not attached, so there is no GPU to find."}
    if stuck():
        return {"result": "stuck", "message": stuck_message()}
    g = dgpu()
    if g:
        if g["driver"] is None and sysfs.have("modprobe") and not sysfs.p("/sys/module/nvidia").exists():
            log("the GPU is there but no driver is loaded: loading nvidia")
            sysfs.run(["modprobe", "nvidia"], timeout=60)
            sleep(1)
            g = dgpu()
            if g and g["driver"]:
                return {"result": "loaded", "message": f"The GPU was there without a driver. It now uses {g['driver']}."}
        elif g["driver"] is None and sysfs.p("/sys/module/nvidia").exists():
            return _bind_dgpu(g, log, sleep)
        return {"result": "present", "message": "The GPU is already on the PCI bus" +
                (f" with the {g['driver']} driver." if g["driver"] else " but has no driver loaded.")}
    log("the GPU is not on the PCI bus: asking the bus to look again")
    try:
        sysfs.write(PCI_RESCAN, 1)
    except OSError as e:
        return {"result": "unknown", "message": f"The PCI bus could not be rescanned: {e}"}
    sleep(2)
    g = dgpu()
    if not g and _resignal_hotplug(log):
        sleep(3)
        try:
            sysfs.write(PCI_RESCAN, 1)
        except OSError:
            pass
        sleep(2)
        g = dgpu()
    if g:
        if g["driver"] is None and sysfs.have("modprobe") and not sysfs.p("/sys/module/nvidia").exists():
            sysfs.run(["modprobe", "nvidia"], timeout=60)
            sleep(1)
            g = dgpu() or g
        return {"result": "rescued", "message": "The GPU is back after a rescan" +
                (f" and uses the {g['driver']} driver." if g.get("driver") else ", but no driver is loaded.")}
    return {"result": "missing", "message": "The GPU is still not on the PCI bus after a rescan. "
            "Restarting is the reliable way to bring it back.\n" + "\n".join(_evidence())}
