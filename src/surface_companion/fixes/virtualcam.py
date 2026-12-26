"""Virtual camera: libcamera -> gstreamer -> v4l2loopback (/dev/video42), so apps without libcamera support can use it.

Follows the linux-surface wiki, Camera-Support, "GStreamer Loopback Device for other Applications". Everything this
writes is marked as managed, and revert removes it. The v4l2loopback package itself is left installed.
"""
from __future__ import annotations

import shutil

from .. import sysfs
from ..hw import camera as hwcamera
from ..pkg import nvidia, planner
from .base import Ctx, Log, WaitingForUser, is_managed, remove_managed, sh, write_managed

MODPROBE_CONF = "/etc/modprobe.d/surface-companion-v4l2loopback.conf"
MODLOAD_CONF = "/etc/modules-load.d/surface-companion-v4l2loopback.conf"
UNIT = "/etc/systemd/user/surface-companion-virtualcam.service"          # system-wide *user* unit: no file lands in a home
UNIT_NAME = "surface-companion-virtualcam.service"
DEVICE = "/dev/video42"
MODPROBE_BODY = 'options v4l2loopback video_nr=42 card_label="virtualcam" exclusive_caps=1 max_buffers=4\n'

FEDORA_MSG = ("Fedora doesn't package v4l2loopback in its own repositories. It comes from RPM Fusion "
              "(akmod-v4l2loopback), a third-party repository this app won't add for you. Enable RPM Fusion Free, "
              "install akmod-v4l2loopback, restart, then apply this fix again (it will only write the configuration).")


# ---------------------------------------------------------------- quoting

def gst_escape(value: str) -> str:
    """For use inside single quotes in a gst-launch pipeline: gstreamer treats a backslash as 'take the next character
    literally', so a literal backslash (camera ids start with one) must be doubled."""
    return value.replace("\\", "\\\\").replace("'", "\\'")


def systemd_quote(arg: str) -> str:
    """One ExecStart word. systemd unquotes C-style, so backslashes are doubled again, and % and $ are special."""
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'


def pipeline(camera_id: str, queue: bool = True) -> list[str]:
    """The gst-launch command from the wiki. Dropping `queue !` is the wiki's tip if the stream stalls."""
    exe = shutil.which("gst-launch-1.0") or "/usr/bin/gst-launch-1.0"
    args = [exe, "libcamerasrc", f"camera-name='{gst_escape(camera_id)}'", "!",
            "video/x-raw,width=1280,height=720,framerate=30/1,format=NV12", "!",
            "videoconvert", "!", "video/x-raw,format=YUY2", "!"]
    if queue:
        args += ["queue", "!"]
    return args + ["v4l2sink", f"device={DEVICE}"]


def unit_text(camera_id: str) -> str:
    return ("[Unit]\nDescription=Virtual camera: libcamera to " + DEVICE + "\n\n[Service]\nType=simple\n"
            "ExecStart=" + " ".join(systemd_quote(a) for a in pipeline(camera_id)) + "\n"
            "Restart=on-failure\nRestartSec=3\n")


# ---------------------------------------------------------------- fix

def available(ctx: Ctx) -> bool:
    return bool(hwcamera.libcamera_cameras())


def choices(ctx: Ctx) -> list[dict]:
    return [{"id": c["id"], "label": f"{c['label']} ({c['id']})"} for c in hwcamera.libcamera_cameras()]


def detect(ctx: Ctx) -> str:
    return "applied" if is_managed(UNIT) and is_managed(MODPROBE_CONF) else "available"


def note(ctx: Ctx) -> str:
    bits = []
    if nvidia.secure_boot_on():
        bits.append("Secure Boot is on, so the v4l2loopback module has to be signed with a key you enrol. Applying makes "
                    "that key if needed (one restart and the blue key screen, password surface), installs "
                    "v4l2loopback-dkms and builds it signed.")
    if ctx.distro.family == "fedora":
        bits.append("On Fedora the module comes from RPM Fusion, which this app does not add.")
    bits.append("If the picture stalls, remove “queue !” from the ExecStart line of the service.")
    return " ".join(bits)


def module_available() -> bool:
    return bool(sysfs.run(["modinfo", "-F", "name", "v4l2loopback"]).stdout.strip())


def _loads() -> bool:
    """Can the module be loaded right now? False under Secure Boot when it is unsigned or signed with a key that
    isn't enrolled."""
    if sysfs.p("/sys/module/v4l2loopback").exists():
        return True
    return sysfs.run(["modprobe", "v4l2loopback"]).returncode == 0


def _install_package(ctx: Ctx, log: Log) -> None:
    fam = ctx.distro.family
    if fam == "debian":
        sh(["apt-get", "install", "-y", "v4l2loopback-dkms"], log, 900)
    elif fam == "arch":
        sh(["pacman", "-S", "--needed", "--noconfirm", "v4l2loopback-dkms"], log, 900)
    elif fam == "fedora":
        raise RuntimeError(FEDORA_MSG)
    else:
        raise RuntimeError("There is no automatic install of v4l2loopback for this distribution. Install it, then apply "
                           "this fix again.")


def _rebuild_signed(log: Log) -> list[str]:
    """Rebuild every v4l2loopback DKMS build so it is signed with the key DKMS now has (it was built before there
    was one, or with a key that was never enrolled). Returns what DKMS said, which names the key it used."""
    from .pl4 import listen
    said: list[str] = []
    status = sysfs.run(["dkms", "status"]).stdout or ""
    done = False
    for line in status.splitlines():
        if line.lower().startswith("v4l2loopback"):
            name, _, ver = line.split(",")[0].partition("/")
            if name and ver:
                sh(["dkms", "install", "-m", name, "-v", ver, "--force"], listen(said, log), 900)
                done = True
    if not done:
        log("no v4l2loopback DKMS build was found to rebuild")
    return said


def _ensure_module(ctx: Ctx, log: Log) -> None:
    secure = nvidia.secure_boot_on()
    if not secure and module_available():
        return
    if secure:
        from . import pl4
        if _loads():
            return
        # Fedora builds this with akmods, which signs with its own key; the others build it with DKMS
        akmods = ctx.distro.family == "fedora" and pl4.key_state(pl4.AKMODS_KEY[1]) == "enrolled"
        if not (akmods or pl4.enrolled_key()):
            # the key that signs the build counts, and only once the firmware has been told to trust it
            pl4.prepare_signing_key(ctx, log)
            raise WaitingForUser(pl4.NEEDS_RESTART)
        log("Secure Boot is on and your signing key is enrolled: building v4l2loopback signed with it")
    if ctx.distro.family == "fedora" and not module_available():
        raise RuntimeError(FEDORA_MSG)
    if not module_available():
        _install_package(ctx, log)
    if secure:
        pl4.require_trusted_signer(_rebuild_signed(log), log)
        if not _loads():
            raise RuntimeError("v4l2loopback is built, but the kernel still refuses to load it with Secure Boot on. "
                               "Restart and apply this again; if it still won't load, send the log.")
    elif not module_available():
        raise RuntimeError("v4l2loopback was installed but no module was built for the running kernel. Install the "
                           "headers for this kernel and apply again.")


def _pick(ctx: Ctx) -> str:
    cams = hwcamera.libcamera_cameras()
    ids = [c["id"] for c in cams]
    wanted = ctx.options.get("choice")
    if not wanted:
        if len(ids) == 1:
            return ids[0]
        raise RuntimeError("Pick which camera to share (front or rear) before applying.")
    if wanted not in ids:                                # never write a string we did not just detect into a unit file
        raise RuntimeError("That camera isn't one libcamera lists. Pick one from the list.")
    return wanted


def _reload_user_managers(log: Log) -> None:
    for user in planner.active_session_users():
        r = sysfs.run(["systemctl", "--user", f"--machine={user}@.host", "daemon-reload"], timeout=30)
        if r.returncode:
            log(f"couldn't reload {user}'s service manager (it will pick the unit up at the next login)")


def apply(ctx: Ctx, log: Log) -> None:
    cam = _pick(ctx)
    _ensure_module(ctx, log)
    written: list[str] = []
    try:
        write_managed(MODPROBE_CONF, MODPROBE_BODY)
        written.append(MODPROBE_CONF)
        write_managed(MODLOAD_CONF, "v4l2loopback\n")
        written.append(MODLOAD_CONF)
        write_managed(UNIT, unit_text(cam))
        written.append(UNIT)
        sh(["modprobe", "v4l2loopback"], log)            # picks its options up from the modprobe.d file
    except Exception:
        for path in written:
            remove_managed(path)                         # leave nothing half-applied
        raise
    _reload_user_managers(log)
    log(f"Virtual camera ready on {DEVICE}. Start it from the Cameras page.")


def revert(ctx: Ctx, log: Log) -> None:
    for user in planner.active_session_users():
        sysfs.run(["systemctl", "--user", f"--machine={user}@.host", "stop", UNIT_NAME], timeout=30)
    for path in (UNIT, MODPROBE_CONF, MODLOAD_CONF):
        remove_managed(path)
    r = sysfs.run(["modprobe", "-r", "v4l2loopback"], timeout=30)
    log("v4l2loopback unloaded" if r.returncode == 0 else
        "v4l2loopback is still in use, so it stays loaded until a restart (the package is left installed)")
    _reload_user_managers(log)


# ---------------------------------------------------------------- start / stop

def installed() -> bool:
    return is_managed(UNIT)


def status(users: list[str]) -> dict:
    """{"installed": bool, "active": {user: "active"|"inactive"|...}} for the Cameras page."""
    if not installed():
        return {"installed": False, "active": {}}
    act = {}
    for u in users:
        r = sysfs.run(["systemctl", "--user", f"--machine={u}@.host", "is-active", UNIT_NAME], timeout=10)
        act[u] = (r.stdout or "").strip() or "unknown"
    return {"installed": True, "active": act}


def set_running(on: bool, users: list[str]) -> None:
    if not installed():
        raise RuntimeError("The virtual camera isn't set up. Apply the fix first.")
    if not users:
        raise RuntimeError("Nobody is logged in to run the camera for.")
    for u in users:
        r = sysfs.run(["systemctl", "--user", f"--machine={u}@.host", "start" if on else "stop", UNIT_NAME], timeout=30)
        if r.returncode:
            raise RuntimeError((r.stderr or "").strip() or f"Could not {'start' if on else 'stop'} the virtual camera for {u}")
