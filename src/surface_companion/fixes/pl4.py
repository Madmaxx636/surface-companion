"""Raise the CPU current limit (PL4 / IccMax, MSR 0x601) on Surface models whose firmware sets it too low.

On a Surface Book 2 (i7-8650U) the firmware leaves MSR_VR_CURRENT_CONFIG at 120, which is below PL1 and PL2, so the
CPU stays near 1.4-1.7 GHz under load. Windows raises it through Intel DPTF; Linux never does.
https://github.com/linux-surface/linux-surface/issues/1041

What is known about the register, and from where:
  * address 0x601 and the name MSR_VR_CURRENT_CONFIG: the Linux kernel (msr-index.h)
  * bits 12:0 are the PL4 limit: the Linux RAPL driver's POWER_LIMIT4_MASK is GENMASK(12, 0), converted with the
    RAPL power unit (1/8 on these CPUs, so watts x 8)
  * bit 31 as a lock bit is NOT confirmed by any source we could read (the public Intel SDM does not document this
    register), and the kernel says PL4 has no lock bit on the MSR interface. It is treated as a lock anyway: if it is
    set, nothing is written. That costs nothing if the guess is wrong.
Every write reads the register first and changes only bits 12:0.

Two ways in, because kernel lockdown (Secure Boot) forbids writing MSRs from user space:
  pl4-current-limit          msr-tools, a boot-and-resume service. Secure Boot off.
  pl4-current-limit-module   a small DKMS kernel module that does the same write itself. Works with Secure Boot on,
                             as long as DKMS signs it with a key you have enrolled.
  pl4-msr-allow-writes       optional: silences the kernel's "unrecognized MSR write" warning (Secure Boot off).
"""
from __future__ import annotations

import re

from .. import sysfs
from ..pkg.distro import parse_os_release
from . import bootloader
from .base import Ctx, Fix, Log, WaitingForUser, is_managed, remove_managed, sh, write_managed

ISSUE = "https://github.com/linux-surface/linux-surface/issues/1041"

AFFECTED = ("Surface Book 2",)          # add other models whose firmware sets PL4 too low here

MSR_ADDR = 0x601
FIELD_MASK = 0x1FFF                     # bits 12:0, the current limit
LOCK_BIT = 1 << 31
UNITS_PER_WATT = 8
WATTS_DEFAULT, WATTS_MIN, WATTS_MAX = 35, 15, 40

CONF = "/etc/surface-companion/pl4.conf"
SCRIPT = "/usr/lib/surface-companion/pl4-apply"
UNIT = "/etc/systemd/system/surface-pl4.service"
UNIT_NAME = "surface-pl4.service"
MSR_LOAD = "/etc/modules-load.d/msr.conf"
ORIG = "/var/lib/surface-companion/pl4-original"

DKMS_NAME, DKMS_VERSION = "surface-companion-pl4", "1.0"
DKMS_SRC = f"/usr/src/{DKMS_NAME}-{DKMS_VERSION}"
MOD_NAME = "surface_pl4"
MOD_OPTIONS = "/etc/modprobe.d/surface-companion-pl4.conf"
MOD_LOAD = "/etc/modules-load.d/surface-companion-pl4.conf"
MOD_PARAMS = f"/sys/module/{MOD_NAME}/parameters"

HEAT = ("It makes the CPU run hotter and use more power while it is working hard, and on the Surface Book the CPU and "
        "the NVIDIA GPU share cooling. Undo it if the fan gets loud or the temperature stays high.")
SB_OFF_HOW = ("Set Secure Boot to “None” in the Surface UEFI (turn off, hold Volume Up while pressing power, then "
              "Security > Secure Boot > Change configuration), restart, and try again.")


# ------------------------------------------------------------------ the arithmetic

def watts_from(options: dict) -> int:
    """The chosen limit in watts, kept between the minimum and the maximum."""
    try:
        w = int(str((options or {}).get("choice", WATTS_DEFAULT)).strip())
    except ValueError:
        w = WATTS_DEFAULT
    return max(WATTS_MIN, min(WATTS_MAX, w))


def new_value(current: int, watts: int) -> int:
    """The register with only bits 12:0 replaced; every other bit stays as read. A locked register is never touched."""
    if current & LOCK_BIT:
        raise RuntimeError(f"MSR 0x601 is locked (bit 31 is set, value 0x{current:x}), so the limit can't be changed. "
                           "Only a restart with different firmware settings could help.")
    return (current & ~FIELD_MASK) | (max(WATTS_MIN, min(WATTS_MAX, watts)) * UNITS_PER_WATT)


def describe(value: int) -> str:
    field = value & FIELD_MASK
    return f"0x{value:x} (limit field {field} = {field / UNITS_PER_WATT:g} W at 8 per watt)"


# ------------------------------------------------------------------ what this machine is

def affected(c: Ctx) -> bool:
    return c.dev.is_surface and c.dev.cpu_vendor == "intel" and c.dev.model_in(AFFECTED)


def secure_boot() -> str:
    out = (sysfs.run(["mokutil", "--sb-state"]).stdout or "").lower()
    return "enabled" if "enabled" in out else ("disabled" if "disabled" in out else "unknown")


def blocked() -> str:
    """Why the kernel won't let user space write MSRs here, or an empty string."""
    lock = sysfs.read("/sys/kernel/security/lockdown", "") or ""
    if secure_boot() == "enabled" or "[integrity]" in lock or "[confidentiality]" in lock:
        return ("Secure Boot is on, so the kernel's lockdown blocks writes to CPU registers. " + SB_OFF_HOW)
    return ""


def _tool(name: str) -> str:
    return (sysfs.run(["sh", "-c", f"command -v {name}"]).stdout or "").strip()


def _read_msr(rdmsr: str) -> int:
    r = sysfs.run([rdmsr, "-p", "0", hex(MSR_ADDR)])
    if r.returncode or not (r.stdout or "").strip():
        raise RuntimeError("Reading MSR 0x601 failed: " + ((r.stderr or r.stdout or "").strip() or "no output"))
    return int(r.stdout.strip(), 16)


def _read_original() -> int | None:
    t = sysfs.read(ORIG, "")
    try:
        return int(t, 0) if t else None
    except ValueError:
        return None


def _save_original(value: int, log: Log) -> None:
    """Remember what the firmware had, once. Later applies never overwrite it."""
    if _read_original() is not None:
        return
    sysfs.p(ORIG).parent.mkdir(parents=True, exist_ok=True)
    sysfs.p(ORIG).write_text(f"0x{value:x}\n")
    log(f"saved the original value 0x{value:x} to {ORIG}")


def _install(ctx: Ctx, pkgs: dict[str, list[str]], log: Log) -> None:
    cmd = {"debian": ["apt-get", "install", "-y"], "fedora": ["dnf", "install", "-y"],
           "arch": ["pacman", "-S", "--needed", "--noconfirm"]}.get(ctx.distro.family)
    names = pkgs.get(ctx.distro.family)
    if not cmd or not names:
        raise RuntimeError(f"Can't install {', '.join(sorted({n for v in pkgs.values() for n in v}))} automatically on "
                           "this distribution. Install it yourself and try again.")
    sh(cmd + names, log, 900)


def _daemon_reload(log: Log) -> None:
    sh(["systemctl", "daemon-reload"], log)


# ------------------------------------------------------------------ way 1: msr-tools and a service

SCRIPT_BODY = """#!/bin/sh
# Raises the CPU current limit (PL4, MSR 0x601). Reads the register, replaces only bits 12:0 and writes it back.
# Run at boot and after resume by surface-pl4.service; the limit comes from /etc/surface-companion/pl4.conf.
set -eu
WATTS=@DEFAULT@
[ -r /etc/surface-companion/pl4.conf ] && . /etc/surface-companion/pl4.conf
case "$WATTS" in ''|*[!0-9]*) WATTS=@DEFAULT@ ;; esac
[ "$WATTS" -ge 15 ] || WATTS=15
[ "$WATTS" -le 40 ] || WATTS=40
RD=$(command -v rdmsr) || { echo "rdmsr (msr-tools) not found" >&2; exit 1; }
WR=$(command -v wrmsr) || { echo "wrmsr (msr-tools) not found" >&2; exit 1; }
modprobe msr 2>/dev/null || true
cur=$("$RD" -p 0 0x601) || exit 1
cur=$((0x$cur))
if [ $((cur & 0x80000000)) -ne 0 ]; then
    echo "MSR 0x601 is locked (bit 31 set); not changing it" >&2
    exit 1
fi
want=$((WATTS * 8))
new=$(( (cur & ~0x1FFF) | want ))
[ "$new" -eq "$cur" ] || "$WR" -a 0x601 "$(printf '0x%x' "$new")"
chk=$("$RD" -p 0 0x601)
chk=$((0x$chk))
if [ $((chk & 0x1FFF)) -ne "$want" ]; then
    echo "MSR 0x601 reads $(printf '0x%x' "$chk") after the write; wanted a limit field of $want" >&2
    exit 1
fi
echo "CPU current limit (PL4) set to $WATTS W: MSR 0x601 = $(printf '0x%x' "$chk")"
""".replace("@DEFAULT@", str(WATTS_DEFAULT))

UNIT_BODY = f"""[Unit]
Description=Raise the CPU current limit (PL4) after boot and resume
After=suspend.target hibernate.target

[Service]
Type=oneshot
ExecStart={SCRIPT}

[Install]
WantedBy=multi-user.target suspend.target hibernate.target
"""


def _wr_files() -> list[str]:
    return [UNIT, SCRIPT, CONF]


def _wr_detect(c: Ctx) -> str:
    return "applied" if all(is_managed(f) for f in _wr_files()) else "available"


def _wr_applies(c: Ctx) -> bool:
    return affected(c) and (not blocked() or _wr_detect(c) == "applied")


def _configured_watts() -> int | None:
    for ln in (sysfs.read(CONF, "") or "").splitlines():
        if ln.startswith("WATTS="):
            try:
                return int(ln.split("=", 1)[1])
            except ValueError:
                return None
    return None


def _wr_note(c: Ctx) -> str:
    out = []
    if _wr_detect(c) == "available":
        if not (_tool("rdmsr") and _tool("wrmsr")):
            out.append("msr-tools isn't installed; it is installed first (apt, dnf or pacman, whichever this "
                       "distribution uses).")
        out.append("Needs Secure Boot off. The kernel logs a harmless “unrecognized MSR write” warning in dmesg; the "
                   "separate option below silences it.")
        return " ".join(out)
    rd = _tool("rdmsr")
    watts = _configured_watts()
    if rd and not blocked():
        try:
            cur = _read_msr(rd)
            ok = watts is not None and (cur & FIELD_MASK) == watts * UNITS_PER_WATT
            out.append(f"MSR 0x601 is now {describe(cur)}." + ("" if ok else
                       " That is not the limit this fix sets; apply again after a restart, or check the service log."))
        except RuntimeError as e:
            out.append(str(e))
    elif blocked():
        out.append("Secure Boot has been turned on since: the limit can't be written until it is off again.")
    if watts:
        out.append(f"Set to {watts} W. To change it, undo the fix and apply it again.")
    return " ".join(out)


def _wr_cleanup(log: Log) -> None:
    sysfs.run(["systemctl", "disable", UNIT_NAME], timeout=30)
    for f in (UNIT, SCRIPT, CONF, MSR_LOAD):
        remove_managed(f)
    sysfs.run(["systemctl", "daemon-reload"], timeout=30)


def _wr_apply(ctx: Ctx, log: Log) -> None:
    why = blocked()
    if why:
        raise RuntimeError(why)
    watts = watts_from(ctx.options)
    if not (_tool("rdmsr") and _tool("wrmsr")):
        log("msr-tools is missing; installing it")
        _install(ctx, {"debian": ["msr-tools"], "fedora": ["msr-tools"], "arch": ["msr-tools"]}, log)
    rd, wr = _tool("rdmsr"), _tool("wrmsr")
    if not (rd and wr):
        raise RuntimeError("rdmsr and wrmsr were not found even after installing msr-tools")
    sh(["modprobe", "msr"], log)
    cur = _read_msr(rd)
    log(f"MSR 0x601 now: {describe(cur)}")
    target = new_value(cur, watts)              # refuses a locked register before anything is written
    _save_original(cur, log)
    try:
        if not sysfs.p(MSR_LOAD).exists():
            write_managed(MSR_LOAD, "msr\n")
        elif not is_managed(MSR_LOAD):
            log(f"{MSR_LOAD} already exists and is yours; leaving it as it is")
        write_managed(CONF, f"# The CPU current limit in watts, between {WATTS_MIN} and {WATTS_MAX}.\nWATTS={watts}\n")
        write_managed(SCRIPT, SCRIPT_BODY, 0o755)
        write_managed(UNIT, UNIT_BODY)
        _daemon_reload(log)
        sh(["systemctl", "enable", UNIT_NAME], log)
        sh([SCRIPT], log)
    except Exception:
        _wr_cleanup(log)
        raise
    log(f"MSR 0x601 after: {describe(_read_msr(rd))} (wanted 0x{target:x})")


def _wr_confirm(ctx: Ctx) -> bool:
    rd = _tool("rdmsr")
    if not rd or _wr_detect(ctx) != "applied":
        return False
    try:
        return (_read_msr(rd) & FIELD_MASK) == watts_from(ctx.options) * UNITS_PER_WATT
    except RuntimeError:
        return False


def _restore_original(log: Log) -> None:
    orig = _read_original()
    rd, wr = _tool("rdmsr"), _tool("wrmsr")
    if orig is None:
        log("The original value wasn't saved, so it can't be written back. A restart restores the firmware default.")
        return
    if not (rd and wr) or blocked():
        log("Can't write to MSR 0x601 now (msr-tools missing or Secure Boot on). A restart restores the firmware "
            "default.")
        return
    sh(["modprobe", "msr"], log)
    cur = _read_msr(rd)
    if cur & LOCK_BIT:
        log("MSR 0x601 is locked; a restart restores the firmware default.")
        return
    back = (cur & ~FIELD_MASK) | (orig & FIELD_MASK)
    if back != cur:
        sh([wr, "-a", hex(MSR_ADDR), hex(back)], log)
    log(f"MSR 0x601 put back: {describe(_read_msr(rd))}")
    sysfs.p(ORIG).unlink(missing_ok=True)


def _wr_revert(ctx: Ctx, log: Log) -> None:
    sysfs.run(["systemctl", "disable", "--now", UNIT_NAME], timeout=30)    # --now: the oneshot isn't running anyway
    _restore_original(log)
    _wr_cleanup(log)


# ------------------------------------------------------------------ way 2: a signed kernel module (DKMS)

MODULE_C = r"""/* Managed by Surface Companion. Remove with the app (Fixes page).
 *
 * Raises the CPU current limit (PL4, MSR_VR_CURRENT_CONFIG 0x601) on a Surface Book 2 and keeps it raised after
 * suspend and hibernate. A module can write the register itself, which the kernel's lockdown (Secure Boot) forbids
 * for user space, so this works with Secure Boot on as long as the module is signed with an enrolled key.
 * Only bits 12:0 (the limit, in 1/8 watt) change; every other bit stays as read. A register with bit 31 set is
 * never written. Unloading puts the original limit back.
 */
#include <linux/module.h>
#include <linux/cpu.h>
#include <linux/dmi.h>
#include <linux/suspend.h>
#include <linux/workqueue.h>
#include <asm/msr.h>

#define VR_MSR     0x601
#define FIELD_MASK 0x1FFFULL
#define LOCK_BIT   (1ULL << 31)

static unsigned int current_limit;
module_param(current_limit, uint, 0444);
MODULE_PARM_DESC(current_limit, "PL4 limit in 1/8 watt (120 to 320); written to bits 12:0 of MSR 0x601");

static bool force;
module_param(force, bool, 0444);
MODULE_PARM_DESC(force, "Load on a machine that is not a Surface Book 2");

static unsigned long long original_value;
module_param(original_value, ullong, 0444);
MODULE_PARM_DESC(original_value, "Bits 12:0 as the firmware left them (read only)");

static bool have_original;

static long set_field(void *arg)
{
	u64 want = *(u64 *)arg, cur, new_val;
	u32 lo, hi;

	if (rdmsr_safe(VR_MSR, &lo, &hi))
		return -EIO;
	cur = ((u64)hi << 32) | lo;
	if (cur & LOCK_BIT)
		return -EPERM;
	new_val = (cur & ~FIELD_MASK) | (want & FIELD_MASK);
	if (new_val != cur && wrmsr_safe(VR_MSR, (u32)new_val, (u32)(new_val >> 32)))
		return -EIO;
	if (rdmsr_safe(VR_MSR, &lo, &hi))
		return -EIO;
	return ((((u64)hi << 32) | lo) & FIELD_MASK) == (want & FIELD_MASK) ? 0 : -EIO;
}

static long get_field(void *arg)
{
	u32 lo, hi;

	if (rdmsr_safe(VR_MSR, &lo, &hi))
		return -EIO;
	*(u64 *)arg = (((u64)hi << 32) | lo) & FIELD_MASK;
	return 0;
}

static int set_all(u64 want)
{
	unsigned int cpu;
	int err = 0;
	long r;

	cpus_read_lock();
	for_each_online_cpu(cpu) {
		r = work_on_cpu(cpu, set_field, &want);
		if (r)
			err = r;
	}
	cpus_read_unlock();
	return err;
}

static int pm_event(struct notifier_block *nb, unsigned long ev, void *unused)
{
	if (ev == PM_POST_SUSPEND || ev == PM_POST_HIBERNATION)
		if (set_all(current_limit))
			pr_warn("surface_pl4: could not set the limit again after resume\n");
	return NOTIFY_OK;
}

static struct notifier_block pm_nb = { .notifier_call = pm_event };

static int __init pl4_init(void)
{
	u64 orig = 0;
	long r;
	int err;

	if (!force && !dmi_match(DMI_PRODUCT_NAME, "Surface Book 2"))
		return -ENODEV;
	if (current_limit < 120 || current_limit > 320) {
		pr_err("surface_pl4: current_limit must be 120 to 320 (15 to 40 W)\n");
		return -EINVAL;
	}
	r = work_on_cpu(0, get_field, &orig);
	if (r)
		return r;
	err = set_all(current_limit);
	if (err) {
		pr_err("surface_pl4: writing MSR 0x601 failed (%d); a locked register gives -EPERM\n", err);
		return err;
	}
	original_value = orig;
	have_original = true;
	register_pm_notifier(&pm_nb);
	pr_info("surface_pl4: limit set to %u/8 W (was %llu)\n", current_limit, orig);
	return 0;
}

static void __exit pl4_exit(void)
{
	unregister_pm_notifier(&pm_nb);
	if (have_original)
		set_all(original_value);
}

module_init(pl4_init);
module_exit(pl4_exit);
MODULE_DESCRIPTION("Raise the CPU current limit (PL4) on a Surface Book 2");
MODULE_LICENSE("GPL");
"""

MODULE_MAKEFILE = "obj-m := surface_pl4.o\n"

MODULE_DKMS = f"""PACKAGE_NAME="{DKMS_NAME}"
PACKAGE_VERSION="{DKMS_VERSION}"
BUILT_MODULE_NAME[0]="{MOD_NAME}"
DEST_MODULE_LOCATION[0]="/updates/dkms"
MAKE[0]="make -C /lib/modules/${{kernelver}}/build M=${{dkms_tree}}/${{PACKAGE_NAME}}/${{PACKAGE_VERSION}}/build modules"
CLEAN="make -C /lib/modules/${{kernelver}}/build M=${{dkms_tree}}/${{PACKAGE_NAME}}/${{PACKAGE_VERSION}}/build clean"
AUTOINSTALL="yes"
"""

# The key DKMS signs modules with, as (private key, certificate). Ubuntu points DKMS at the key its own Secure Boot
# tools keep; elsewhere DKMS keeps its own. Fedora's akmods, which is not DKMS, has a third.
DKMS_KEY = ("/var/lib/dkms/mok.key", "/var/lib/dkms/mok.pub")
UBUNTU_KEY = ("/var/lib/shim-signed/mok/MOK.priv", "/var/lib/shim-signed/mok/MOK.der")
AKMODS_KEY = ("/etc/pki/akmods/private/private_key.priv", "/etc/pki/akmods/certs/public_key.der")
DKMS_CONFIGS = ("/etc/dkms/framework.conf", "/etc/dkms/framework.conf.d/*.conf")


def _mod_files() -> list[str]:
    return [MOD_OPTIONS, MOD_LOAD, f"{DKMS_SRC}/dkms.conf", f"{DKMS_SRC}/Makefile"]


def _mod_detect(c: Ctx) -> str:
    return "applied" if all(is_managed(f) for f in _mod_files()) else "available"


def _mod_applies(c: Ctx) -> bool:
    return affected(c) and (bool(blocked()) or _mod_detect(c) == "applied")


def dkms_key() -> tuple[str, str]:
    """(private key, certificate) DKMS signs with here: what its settings say, else the usual one for this system."""
    release = parse_os_release(sysfs.read("/etc/os-release", "") or "")
    ubuntu = release.get("ID") == "ubuntu" or release.get("ID_LIKE", "").startswith("ubuntu")
    priv, cert = UBUNTU_KEY if ubuntu else DKMS_KEY
    for pattern in DKMS_CONFIGS:
        for path in sysfs.glob(pattern):
            for name, value in re.findall(r"""^\s*(mok_signing_key|mok_certificate)=["']?([^"'\s#]+)""",
                                          sysfs.read(path, "") or "", re.M):
                if "$" not in value:
                    priv, cert = (value, cert) if name == "mok_signing_key" else (priv, value)
    return priv, cert


def key_state(cert: str) -> str:
    """"enrolled" if the firmware trusts this certificate, "queued" if it asks at the next restart, else ""."""
    if not sysfs.p(cert).exists():
        return ""
    r = sysfs.run(["mokutil", "--test-key", cert])
    said = (r.stdout or "") + (r.stderr or "")
    if "already enrolled" in said:
        return "enrolled"
    return "queued" if "in the enrollment request" in said else ""


def enrolled_key() -> tuple[str, str] | None:
    """The key DKMS signs with, if it exists and is enrolled. Another enrolled key is no use: the kernel loads a
    module only when it trusts whoever signed that module."""
    priv, cert = dkms_key()
    return (priv, cert) if sysfs.p(priv).exists() and key_state(cert) == "enrolled" else None


def _live_limit() -> int | None:
    return sysfs.read_int(f"{MOD_PARAMS}/current_limit")


def _mod_note(c: Ctx) -> str:
    if _mod_detect(c) == "applied":
        live = _live_limit()
        if live is None:
            return "The module isn't loaded right now; restart, or check that it was signed and built for this kernel."
        return f"The module is loaded: limit {live / UNITS_PER_WATT:g} W. To change it, undo the fix and apply it again."
    out = ["For Secure Boot on: the kernel forbids writing CPU registers from user space, so this builds a tiny kernel "
           "module (DKMS) that does the write itself. It must be signed with a key you have enrolled, the same kind "
           "of key the NVIDIA driver needs. Or turn Secure Boot off and use the plain option. " + SB_OFF_HOW]
    if not enrolled_key():
        out.append("No enrolled signing key was found yet. Applying this gets one ready and asks you to restart once "
                   f"and approve it on the blue key screen (password {KEY_PASSWORD}); then apply it again."
                   + (" The key is waiting for that restart now." if key_state(dkms_key()[1]) == "queued" else ""))
    return " ".join(out)


KEY_PASSWORD = "surface"                  # typed once in the blue key-enrolment screen; the same one linux-surface uses
KEY_NAME = "Surface Companion module signing"
KEY_HASH = "/var/lib/surface-companion/mok-password-hash"


def _queue_key(cert: str, log: Log) -> None:
    """Have the firmware ask about this certificate at the next restart."""
    if key_state(cert) == "queued":
        log("the key is already waiting to be enrolled")
        return
    made = sysfs.run(["mokutil", f"--generate-hash={KEY_PASSWORD}"])
    if made.returncode or not (made.stdout or "").strip():
        raise RuntimeError("Couldn't prepare the key password: " + ((made.stderr or "").strip() or "no output"))
    sysfs.p(KEY_HASH).parent.mkdir(parents=True, exist_ok=True)
    sysfs.p(KEY_HASH).write_text(made.stdout.strip() + "\n")
    sysfs.p(KEY_HASH).chmod(0o600)
    sh(["mokutil", "--import", cert, "--hash-file", KEY_HASH], log)
    sysfs.p(KEY_HASH).unlink(missing_ok=True)


def prepare_signing_key(ctx: Ctx, log: Log) -> None:
    """Make the key DKMS signs with, if there isn't one yet, and queue it for enrolment. It only takes effect after a
    restart and one visit to the firmware's blue key screen, so callers then tell the person exactly that."""
    priv, cert = dkms_key()
    if not _tool("mokutil"):
        log("mokutil is missing; installing it")
        _install(ctx, {"debian": ["mokutil"], "fedora": ["mokutil"], "arch": ["mokutil"]}, log)
    if not (sysfs.p(priv).exists() and sysfs.p(cert).exists()):
        if (priv, cert) == UBUNTU_KEY and _tool("update-secureboot-policy"):
            sh(["update-secureboot-policy", "--new-key"], log)     # Ubuntu's own recipe: a key good for modules only
        if not (sysfs.p(priv).exists() and sysfs.p(cert).exists()):
            if not _tool("openssl"):
                _install(ctx, {"debian": ["openssl"], "fedora": ["openssl"], "arch": ["openssl"]}, log)
            sysfs.p(priv).parent.mkdir(parents=True, exist_ok=True)
            sh(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-keyout", priv, "-outform", "DER",
                "-out", cert, "-nodes", "-days", "36500", "-subj", f"/CN={KEY_NAME}/"], log)
            sysfs.p(priv).chmod(0o600)
        log(f"made a module signing key in {priv}")
    _queue_key(cert, log)


def listen(said: list[str], log: Log) -> Log:
    """A log that also keeps the lines, for reading back what a command reported."""
    def both(line: str) -> None:
        said.append(line)
        log(line)
    return both


def require_trusted_signer(said: list[str], log: Log) -> None:
    """After a DKMS build, with Secure Boot on: the certificate DKMS says it signed with has to be enrolled, so queue
    it if it isn't. DKMS's own word counts for more than dkms_key(), which is a prediction."""
    certs = [m.group(1) for line in said if (m := re.search(r"Public certificate \(MOK\):\s*(\S+)", line))]
    if certs and key_state(certs[-1]) != "enrolled":
        _queue_key(certs[-1], log)
        raise WaitingForUser(NEEDS_RESTART)


APPLY_AGAIN = " After that restart finishes, apply this fix again."    # setup does this itself, and leaves it out
NEEDS_RESTART = ("One restart is needed first, because Secure Boot only trusts a module signed with a key you "
                 "approve at start-up. The key is ready. Restart; a blue screen (“Perform MOK management”) appears and "
                 "waits only a few seconds, so press a key: choose Enroll MOK, then Continue, then Yes, and type the "
                 f"password {KEY_PASSWORD} (or the one you chose, if a driver installer asked you for one).") + APPLY_AGAIN


def _mod_apply(ctx: Ctx, log: Log) -> None:
    watts = watts_from(ctx.options)
    secure = bool(blocked())
    if secure and not enrolled_key():
        prepare_signing_key(ctx, log)
        raise WaitingForUser(NEEDS_RESTART)
    if not _tool("dkms"):
        log("dkms is missing; installing it")
        _install(ctx, {"debian": ["dkms"], "fedora": ["dkms"], "arch": ["dkms"]}, log)
    if not _tool("dkms"):
        raise RuntimeError("dkms was not found even after installing it")
    if not sysfs.p(f"/lib/modules/{ctx.dev.kernel}/build").exists():
        raise RuntimeError(f"The kernel headers for {ctx.dev.kernel} are not installed, so the module can't be built. "
                           "Install them (on Ubuntu: linux-headers-surface) and try again.")
    for d in (DKMS_SRC,):
        if sysfs.p(d).exists() and not is_managed(f"{d}/dkms.conf"):
            raise RuntimeError(f"{d} already exists and wasn't created by this app; not overwriting it")
    sysfs.p(DKMS_SRC).mkdir(parents=True, exist_ok=True)
    sysfs.p(f"{DKMS_SRC}/surface_pl4.c").write_text(MODULE_C)
    write_managed(f"{DKMS_SRC}/Makefile", MODULE_MAKEFILE)
    write_managed(f"{DKMS_SRC}/dkms.conf", MODULE_DKMS)
    try:
        if f"{DKMS_NAME}/{DKMS_VERSION}" not in (sysfs.run(["dkms", "status"]).stdout or ""):
            sh(["dkms", "add", "-m", DKMS_NAME, "-v", DKMS_VERSION], log)
        said: list[str] = []
        sh(["dkms", "install", "-m", DKMS_NAME, "-v", DKMS_VERSION], listen(said, log), 900)
        if secure:
            require_trusted_signer(said, log)
        write_managed(MOD_OPTIONS, f"options {MOD_NAME} current_limit={watts * UNITS_PER_WATT}\n")
        write_managed(MOD_LOAD, f"{MOD_NAME}\n")
        sysfs.run(["modprobe", "-r", MOD_NAME], timeout=30)       # a copy loaded with other settings
        _load(secure, log)
        orig = sysfs.read_int(f"{MOD_PARAMS}/original_value")
        if orig is not None:
            _save_original(orig, log)
        log(f"{MOD_NAME} loaded: limit {_live_limit()} (1/8 W)")
    except Exception:
        _mod_cleanup(log)
        raise


def _load(secure: bool, log: Log) -> None:
    try:
        sh(["modprobe", MOD_NAME], log)
    except RuntimeError as e:
        if not (secure and "Key was rejected" in str(e)):
            raise
        signer = (sysfs.run(["modinfo", "-F", "signer", MOD_NAME]).stdout or "").strip()
        raise RuntimeError(f"Secure Boot refused the driver, signed by “{signer or 'nobody'}”, although the signing key "
                           "looked enrolled. Restart and apply this again; if it still fails, send the log.") from e


def _mod_cleanup(log: Log) -> None:
    sysfs.run(["modprobe", "-r", MOD_NAME], timeout=30)           # puts the original limit back as it unloads
    sysfs.run(["dkms", "remove", "-m", DKMS_NAME, "-v", DKMS_VERSION, "--all"], timeout=300)
    for f in (MOD_OPTIONS, MOD_LOAD, f"{DKMS_SRC}/dkms.conf", f"{DKMS_SRC}/Makefile"):
        remove_managed(f)
    for f in (f"{DKMS_SRC}/surface_pl4.c",):
        sysfs.p(f).unlink(missing_ok=True)
    try:
        sysfs.p(DKMS_SRC).rmdir()
    except OSError:
        pass


def _mod_confirm(ctx: Ctx) -> bool:
    return _mod_detect(ctx) == "applied" and _live_limit() == watts_from(ctx.options) * UNITS_PER_WATT


def _mod_revert(ctx: Ctx, log: Log) -> None:
    _mod_cleanup(log)
    if sysfs.p(f"/sys/module/{MOD_NAME}").exists():
        log("The module is still loaded; a restart removes it and restores the firmware default.")
    else:
        sysfs.p(ORIG).unlink(missing_ok=True)
        log("The module is unloaded and the original limit is back.")


# ------------------------------------------------------------------ the optional kernel argument

ALLOW = "msr.allow_writes=on"


def _allow_detect(c: Ctx) -> str:
    return "applied" if bootloader.in_use(ALLOW) or bootloader.in_config(ALLOW) else "available"


def _allow_applies(c: Ctx) -> bool:
    return affected(c) and bootloader.can_manage() and (not blocked() or _allow_detect(c) == "applied")


# ------------------------------------------------------------------ choices and the catalogue

def choices(ctx: Ctx) -> list[dict]:
    first = [{"id": str(WATTS_DEFAULT), "label": f"{WATTS_DEFAULT} W (default)", "default": True}]
    return first + [{"id": str(w), "label": f"{w} W"} for w in range(WATTS_MIN, WATTS_MAX + 1, 5) if w != WATTS_DEFAULT]


def preview_wr(ctx: Ctx) -> list[str]:
    w = watts_from(ctx.options)
    return [f"modprobe msr; read MSR 0x601 and replace only bits 12:0 with {w * UNITS_PER_WATT} ({w} W)",
            f"write {CONF}, {SCRIPT}, {UNIT}, {MSR_LOAD}", "systemctl daemon-reload; systemctl enable surface-pl4.service",
            f"save the original value to {ORIG}"]


def preview_mod(ctx: Ctx) -> list[str]:
    w = watts_from(ctx.options)
    return [f"write the module source to {DKMS_SRC} and build it with dkms (signed with your enrolled key)",
            f"write {MOD_OPTIONS} (current_limit={w * UNITS_PER_WATT}) and {MOD_LOAD}", f"modprobe {MOD_NAME}"]


def fixes() -> list[Fix]:
    return [
        Fix("pl4-current-limit", "CPU stuck below 2 GHz under load (Surface Book 2)",
            "The firmware sets the CPU's peak current limit (PL4, MSR 0x601) below the power limits and Linux never "
            f"raises it, so the CPU stays around 1.4-1.7 GHz when busy. This raises it to {WATTS_DEFAULT} W (you can pick "
            f"{WATTS_MIN} to {WATTS_MAX}) "
            "at every boot and after sleep, changing only the limit field. " + HEAT,
            "Performance", ISSUE, "optional",
            applies=_wr_applies, detect=_wr_detect, apply=_wr_apply, revert=_wr_revert, note=_wr_note,
            choices=choices, confirm=_wr_confirm, preview=preview_wr, conflicts=("pl4-current-limit-module",)),
        Fix("pl4-current-limit-module", "CPU stuck below 2 GHz under load, with Secure Boot on (Surface Book 2)",
            "Same fix as the one for Secure Boot off, for when Secure Boot is on: a small kernel module built with DKMS "
            f"raises the CPU's peak current limit (PL4) to {WATTS_DEFAULT} W (pick {WATTS_MIN} to {WATTS_MAX}) at every "
            "boot and after sleep. It has "
            "to be signed with a key you have enrolled. " + HEAT,
            "Performance", ISSUE, "optional",
            applies=_mod_applies, detect=_mod_detect, apply=_mod_apply, revert=_mod_revert, note=_mod_note,
            choices=choices, confirm=_mod_confirm, preview=preview_mod, conflicts=("pl4-current-limit",)),
        Fix("pl4-msr-allow-writes", "Silence the “unrecognized MSR write” warning (Surface Book 2)",
            "Writing the CPU register makes the kernel log a harmless “Write to unrecognized MSR” warning in dmesg. "
            "This adds msr.allow_writes=on to the kernel command line so it stops. Only useful together with the CPU "
            "limit fix, and not needed at all if you don't mind the warning.",
            "Performance", ISSUE, "optional",
            applies=_allow_applies, detect=_allow_detect,
            apply=lambda c, log: bootloader.add(ALLOW, log), revert=lambda c, log: bootloader.remove(ALLOW, log),
            reboot=True),
    ]
