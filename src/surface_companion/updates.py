"""Unattended updates for Surface parts only: Surface Companion itself and the packages from the linux-surface
repository that are installed (kernel, iptsd, libwacom-surface, the Secure Boot key, surface-dtx-daemon, ...).
Nothing else on the system is upgraded; other packages are left to the system's own updater.

Run by surface-companion-update.service (as root, its own unit so that updating the app doesn't kill the run):
a few minutes after start-up, every 12 hours, after waking and at login. It does nothing until an administrator turns
it on, and skips when the battery is low or the connection is metered.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from . import __version__, automation, errorlog, kernels, sysfs, records
from .hw import battery
from .pkg import catalog, distro as dist, usbkit

Log = Callable[[str], None]
PARTS = ("app", "surface")
THROTTLE = 3600                      # login and wake can come in bursts
MIN_BATTERY, LONG = 30, 3 * 3600
CACHE = Path("/var/cache/surface-companion")


def state_path() -> Path:
    return Path(os.environ.get("SC_STATE_DIR", "/var/lib/surface-companion")) / "updates.json"


def _fits(key: str, v) -> bool:
    """A saved value has the shape this version writes. Anything else is left at its default."""
    if key in ("enabled", "force"):
        return isinstance(v, bool)
    if key == "last_run":
        return records.number(v)
    if key == "channel":
        return v in CHANNELS
    if key == "result":
        return v is None or (isinstance(v, dict) and records.stamp(v.get("t")) and isinstance(v.get("updated", {}), dict)
                             and all(isinstance(v.get(k, []), list) for k in ("errors", "warnings", "packages")))
    if key == "running":
        return v is None or (isinstance(v, dict) and records.number(v.get("t")) and isinstance(v.get("text"), str)
                             and (v.get("percent") is None or records.number(v["percent"])))
    return True


def load() -> dict:
    s = {"enabled": False, "parts": {p: True for p in PARTS}, "last_run": 0, "force": False, "result": None,
         "running": None, "channel": "stable"}
    try:
        saved = json.loads(state_path().read_text())
    except (OSError, ValueError):
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    parts = saved.pop("parts", None)
    parts = parts if isinstance(parts, dict) else {}
    s.update({k: v for k, v in saved.items() if _fits(k, v)})
    if "surface" not in parts and "system" in parts:      # before 0.9.1 this was "every system package"
        parts["surface"] = parts["system"]
    s["parts"].update({k: bool(v) for k, v in parts.items() if k in PARTS})
    return s


def save(s: dict) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1))
    os.chmod(tmp, 0o644)
    os.replace(tmp, p)


def step(text: str, percent: int | None = None) -> None:
    """Record what an update run is doing right now, for the Software page. Never lets a write problem stop the run."""
    try:
        s = load()
        s["running"] = {"text": text, "percent": percent, "t": int(time.time())}
        save(s)
    except OSError:
        pass


CHANNELS = ("stable", "beta")
BETA_SOURCES = "/etc/apt/sources.list.d/surface-companion-beta.sources"
BETA_SOURCES_TEXT = """Types: deb
URIs: https://madmaxx636.github.io/surface-companion/apt
Suites: beta
Components: main
Signed-By: /usr/share/keyrings/surface-companion-archive.gpg
"""


def channel() -> str:
    c = load().get("channel")
    return c if c in CHANNELS else "stable"


def set_channel(name: str) -> str:
    """Stable gets milestone releases; beta gets every build as it is made. On Debian-family systems the beta channel
    also adds a second apt source (the "beta" suite), so apt and the software centre follow it too."""
    global _app_cache
    if name not in CHANNELS:
        raise ValueError("The channel is stable or beta")
    s = load()
    s["channel"] = name
    save(s)
    _app_cache = None
    path = sysfs.p(BETA_SOURCES)
    if name == "beta":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(BETA_SOURCES_TEXT)
    else:
        path.unlink(missing_ok=True)
    return name


def configure(enabled: bool | None = None, parts: dict | None = None) -> None:
    s = load()
    if enabled is not None:
        s["enabled"] = bool(enabled)
    for k, v in (parts or {}).items():
        if k in PARTS:
            s["parts"][k] = bool(v)
    save(s)


# ------------------------------------------------------------------ conditions

def metered() -> bool:
    if not sysfs.have("nmcli"):
        return False
    out = sysfs.run(["nmcli", "-t", "-f", "GENERAL.METERED", "device", "show"], timeout=15).stdout
    return any(line.split(":", 1)[-1].strip() == "yes" for line in out.splitlines())


def why_not_now() -> str | None:
    if automation.on_ac() is False:
        pct = (battery.state() or {}).get("percent")
        if pct is not None and pct < MIN_BATTERY:
            return f"the battery is below {MIN_BATTERY}%"
    if metered():
        return "the network connection is metered"
    return None


def restart_needed(family: str) -> bool:
    if sysfs.p("/run/reboot-required").exists():
        return True
    if family != "debian":          # the running kernel's modules are gone once a new kernel replaced it
        return not sysfs.p(f"/usr/lib/modules/{os.uname().release}").exists()
    return False


# ------------------------------------------------------------------ the parts. Each returns how much it updated.

def _run(argv: list[str], log: Log, ok=(0,), timeout: float = LONG):
    log("$ " + " ".join(argv))
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "a", "LC_ALL": "C"}
    r = sysfs.run(argv, timeout=timeout, env=env)
    if r.returncode not in ok:
        tail = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or ["no output"]
        raise RuntimeError(f"{argv[0]} failed ({r.returncode}): {tail[0]}")
    return r


def _repo_index_names() -> set[str]:
    """Every package the linux-surface Debian repository offers, from apt's downloaded index."""
    names: set[str] = set()
    for f in sysfs.glob("/var/lib/apt/lists/*surfacelinux*_Packages"):
        names.update(line[9:].strip() for line in (sysfs.read(f, "") or "").splitlines() if line.startswith("Package: "))
    return names


def _installed_debian() -> set[str]:
    r = sysfs.run(["dpkg-query", "-W", "-f=${Status} ${Package}\n"], timeout=60)
    return {line.split()[-1] for line in r.stdout.splitlines() if line.startswith("install ok installed ")}


def surface_packages(family: str) -> list[str]:
    """The installed packages that come from the linux-surface repository."""
    if family == "debian":
        offered = _repo_index_names()
        if offered:
            return sorted(offered & _installed_debian())
    d = dist.Distro(id="", family=family, name="", version="")
    names = [n for c in catalog.COMPONENTS if c.needs_repo for n in c.packages.get(family, [])]
    return [n for n in dict.fromkeys(names) if dist.installed_version(d, n)]


def _surface_source() -> str | None:
    for f in sysfs.glob("/etc/apt/sources.list.d/*.list") + sysfs.glob("/etc/apt/sources.list.d/*.sources"):
        if "surfacelinux" in (sysfs.read(f, "") or ""):
            return str(f)
    return None


def update_surface(family: str, log: Log, warnings: list[str] | None = None, names: list[str] | None = None) -> int:
    """Upgrade only the installed linux-surface packages (and whatever they strictly need). Returns how many."""
    pkgs = surface_packages(family)
    if not pkgs:
        log("No linux-surface packages are installed.")
        return 0
    if family == "debian":
        src = _surface_source()
        refresh = ["apt-get", "update"]
        if src:      # refresh the linux-surface list only; the rest of the system is not this app's business
            refresh += ["-o", f"Dir::Etc::sourcelist={src}", "-o", "Dir::Etc::sourceparts=-",
                        "-o", "APT::Get::List-Cleanup=0"]
        step("Looking for new Surface packages")
        refreshed = _run(refresh, log, ok=(0, 100))
        if refreshed.returncode:
            for line in [x[2:].strip() for x in refreshed.stderr.splitlines() if x.startswith("E:")] or \
                    ["a software source could not be refreshed"]:
                log(f"warning: {line}")
                if warnings is not None:
                    warnings.append(line)
        keep = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]
        plan = _run(["apt-get", "-s", "install", "--only-upgrade", *pkgs], log).stdout
        n = sum(1 for line in plan.splitlines() if line.startswith("Inst "))
        if names is not None:
            names.extend(line.split()[1] for line in plan.splitlines() if line.startswith("Inst ") and len(line.split()) > 1)
        if any(line.startswith("Remv ") for line in plan.splitlines()):
            raise RuntimeError("updating the Surface packages would remove other packages; update them by hand")
        if n:
            step(f"Installing {n} Surface package update{'s' if n != 1 else ''}")
            _run(["apt-get", "-y", *keep, "install", "--only-upgrade", *pkgs], log)
    elif family == "fedora":
        listed = _run(["dnf", "-q", "check-update", "--refresh", *pkgs], log, ok=(0, 100))
        n = sum(1 for line in listed.stdout.splitlines() if len(line.split()) == 3) if listed.returncode == 100 else 0
        if n:
            step(f"Installing {n} Surface package update{'s' if n != 1 else ''}")
            _run(["dnf", "-y", "upgrade", *pkgs], log)
    elif family == "arch":
        note = ("On Arch, update the Surface packages with the rest of the system (pacman -Syu); "
                "updating them on their own would be a partial upgrade, which Arch doesn't support.")
        log(note)
        if warnings is not None:
            warnings.append(note)
        return 0
    else:
        raise RuntimeError("Automatic updates aren't supported on this distribution.")
    return n


def _version(text: str) -> tuple:
    """Sorts 0.20.1~beta.2 before 0.20.1, and both after 0.20.0 (the same order apt uses)."""
    nums = [int(x) for x in re.findall(r"\d+", re.split(r"[~-]", text.lstrip("v"), maxsplit=1)[0])[:3]]
    nums += [0] * (3 - len(nums))
    beta = re.search(r"(?:~|-|\.)beta\.?(\d+)", text)
    return tuple(nums) + ((0, int(beta.group(1))) if beta else (1, 0))


def latest_release(chan: str, opener=urllib.request.urlopen) -> dict:
    """The newest release for a channel: stable is GitHub's "latest" (it never counts pre-releases); beta is the newest
    of everything, pre-releases included."""
    if chan != "beta":
        with opener(usbkit.RELEASE_API, timeout=30) as r:
            return json.loads(r.read().decode())
    with opener(usbkit.RELEASES_API + "?per_page=20", timeout=30) as r:
        found = [x for x in json.loads(r.read().decode()) if isinstance(x, dict) and not x.get("draft")]
    if not found:
        raise RuntimeError("No releases were found")
    return max(found, key=lambda x: _version(x.get("tag_name", "")))


_app_cache: tuple[float, str, str] | None = None


def app_status(family: str, opener=urllib.request.urlopen, now: Callable[[], float] = time.time) -> dict:
    """Is a newer release than this one published, on this channel? Looked up at most once an hour; never raises."""
    global _app_cache
    chan = channel()
    out = {"current": __version__, "latest": "", "available": False, "installable": family == "debian", "error": "",
           "channel": chan}
    try:
        if not _app_cache or _app_cache[2] != chan or now() - _app_cache[0] > 3600:
            tag = latest_release(chan, opener).get("tag_name", "").lstrip("v")
            _app_cache = (now(), tag, chan)
        out["latest"] = _app_cache[1]
        out["available"] = bool(out["latest"]) and _version(out["latest"]) > _version(__version__)
    except Exception as e:  # noqa: BLE001 - offline is normal
        out["error"] = str(e)
    return out


def update_app(family: str, log: Log, opener=urllib.request.urlopen) -> str | None:
    """Install a newer release's .deb, after checking it against the checksum published with it."""
    if family != "debian":
        return None
    step("Checking for a new Surface Companion")
    rel = latest_release(channel(), opener)
    tag = rel.get("tag_name", "")
    if _version(tag) <= _version(__version__):
        return None
    CACHE.mkdir(parents=True, exist_ok=True)
    last = [-10]

    def progress(got: int, total: int) -> None:
        pct = int(got * 100 / total) if total else None
        if pct is None or pct - last[0] >= 10 or pct == 100:
            last[0] = pct if pct is not None else last[0]
            step(f"Downloading Surface Companion {tag.lstrip('v')}", pct)
    step(f"Downloading Surface Companion {tag.lstrip('v')}", 0)
    name = usbkit.fetch_release_deb(CACHE, log, opener, progress, release=rel)
    step(f"Installing Surface Companion {tag.lstrip('v')}")
    _run(["apt-get", "install", "-y", str(CACHE / name)], log)
    return tag.lstrip("v")


# ------------------------------------------------------------------ one run

def _why(e: BaseException) -> str:
    """An error in words. A network error's own text is wrapped in <...>, which a notification takes for formatting
    and hides, leaving "app:" and nothing else."""
    if isinstance(e, urllib.error.URLError) and not isinstance(e, urllib.error.HTTPError):
        return f"couldn't reach the download server ({e.reason})"
    return str(e).strip() or type(e).__name__

def run(log: Log, family: str | None = None, now: Callable[[], float] = time.time) -> dict | None:
    s = load()
    if not s["enabled"]:
        log("Automatic updates are off.")
        return None
    if not s["force"] and now() - s["last_run"] < THROTTLE:
        log("Checked recently.")
        return None
    why = why_not_now()
    if why and not s["force"]:
        log(f"Not updating now: {why}.")
        return None
    family = family or dist.detect().family
    updated, errors = {"surface": 0, "app": None}, []
    kernels_before = set(kernels.installed())
    warnings: list[str] = []
    names: list[str] = []
    steps = {"surface": lambda: update_surface(family, log, warnings, names), "app": lambda: update_app(family, log)}
    for part, step in steps.items():          # the app last: installing it restarts the background service
        if not s["parts"].get(part):
            continue
        try:
            updated[part] = step()
        except Exception as e:  # noqa: BLE001 - one failing part must not stop the others
            log(f"{part}: {_why(e)}")
            errors.append(f"{part}: {_why(e)}")
            errorlog.record(f"updates: {part}", exc=e, level="warning")
    s = load()                                 # settings may have changed while this ran
    result = {"t": int(now()), "updated": updated, "errors": errors, "warnings": warnings, "restart": restart_needed(family), "packages": names[:20],
              "new_kernel": next(iter(sorted(set(kernels.installed()) - kernels_before, key=kernels._key, reverse=True)), "")}
    s.update(last_run=0 if errors else int(now()), force=False, result=result, running=None)
    save(s)
    return result


def describe(result: dict) -> tuple[str, str] | None:
    """Notification title and text, or None when there is nothing worth interrupting for."""
    u = result.get("updated") or {}
    done = []
    if u.get("surface"):
        pk = result.get("packages") or []
        shown = ", ".join(pk[:3]) + (f" and {len(pk) - 3} more" if len(pk) > 3 else "") if pk else ""
        done.append(f"{u['surface']} Surface package{'s' if u['surface'] != 1 else ''}" + (f" ({shown})" if shown else ""))
    if u.get("app"):
        done.append(f"Surface Companion {u['app']}")
    if done:
        text = "Updated " + ", ".join(done) + "."
        if result.get("restart"):
            text += " Restart soon to finish."
        if result.get("new_kernel"):
            text += " If something stops working after the restart, choose the older kernel under Software & Updates."
        if result.get("errors"):
            text += " Some updates failed."
        return "Updates installed", text
    if result.get("errors"):
        return "An update failed", str(result["errors"][0])
    return None
