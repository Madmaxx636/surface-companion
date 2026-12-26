"""Raise the CPU current limit (PL4, MSR 0x601): the arithmetic, both ways of applying it, and the setup offer."""
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from conftest import put
from surface_companion import device, fixes, sysfs
from surface_companion.fixes import auto, pl4
from surface_companion.fixes.base import MARK, Ctx
from surface_companion.pkg import distro as dist
from surface_companion.ui import welcome

DEFAULT_REG = 0x4000 | 35 * 8                       # what the default limit writes over the firmware value
FIRMWARE = 0x4078                                  # limit field 120 (15 W) plus bit 14, which must survive


def ctx(model="Surface Book 2", family="book", cpu="intel", options=None, kernel="7.3.6-1-surface"):
    c = Ctx(device.Device(vendor="Microsoft Corporation", model=model, family=family, cpu_vendor=cpu, is_surface=True,
                          kernel=kernel), dist.Distro(id="ubuntu", family="debian"))
    c.options = options or {}
    return c


class Machine:
    """Stands in for the commands the fixes run: the register, msr-tools, mokutil, dkms and modprobe."""

    def __init__(self, root, reg=FIRMWARE, sb="disabled", tools=True, enrolled=False):
        self.root, self.reg, self.sb, self.tools, self.enrolled = root, reg, sb, tools, enrolled
        self.queued = False
        self.ubuntu_tool = False        # update-secureboot-policy is installed
        self.signs_with = None          # the certificate DKMS says it signed with
        self.rejects = False            # the kernel refuses the built module
        self.calls: list[list[str]] = []
        self.writes: list[int] = []

    def run(self, argv, timeout=10, **kw):
        a = list(argv)
        out = lambda s="", rc=0, err="": subprocess.CompletedProcess(a, rc, s, err)  # noqa: E731
        if a[:2] == ["mokutil", "--sb-state"]:
            return out(f"SecureBoot {self.sb}\n")
        if a[:2] == ["mokutil", "--list-new"]:
            return out("[key 1]\nSubject: CN=Surface Companion module signing\n" if self.queued else "MokListRT is empty\n")
        if a and a[0] == "mokutil" and a[1].startswith("--generate-hash"):
            return out("$6$salt$hashvalue\n")
        if a[:2] == ["mokutil", "--test-key"]:        # enrolled: True for every key, or the certificates that are
            if self.enrolled is True or a[2] in (self.enrolled or ()):
                return out(f"{a[2]} is already enrolled\n")
            if self.queued:
                return out(f"{a[2]} is already in the enrollment request\n")
            return out(f"{a[2]} is not enrolled\n")
        if a[:3] == ["modinfo", "-F", "signer"]:
            return out("DKMS module signing key\n")
        if a[:2] == ["sh", "-c"] and "command -v" in a[2]:
            name = a[2].split()[-1]
            have = name in ("mokutil", "modprobe", "openssl") or (name in ("rdmsr", "wrmsr", "dkms") and self.tools) \
                or (name == "update-secureboot-policy" and self.ubuntu_tool)
            return out(f"/usr/sbin/{name}\n" if have else "", 0 if have else 1)
        if a and a[0].endswith("rdmsr"):
            return out(f"{self.reg:x}\n")
        if a and a[0].endswith("wrmsr"):
            self.reg = int(a[-1], 16)
            self.writes.append(self.reg)
            return out()
        if a[:2] == ["dkms", "status"]:
            return out("")
        self.calls.append(a)
        return out()

    def sh(self, argv, log, timeout=300):
        a = list(argv)
        if a and a[0] == pl4.SCRIPT:                       # what the service runs: the same read-modify-write
            self.reg = pl4.new_value(self.reg, pl4.watts_from({"choice": str(pl4._configured_watts())}))
            self.writes.append(self.reg)
            return
        if a and a[0].endswith("wrmsr"):                    # the real sh() goes through sysfs.run
            self.run(a)
            return
        if a[:2] == ["apt-get", "install"]:
            self.tools = True
        if a and a[0] == "openssl":                         # makes the key and the certificate it was asked for
            put(self.root, a[a.index("-keyout") + 1], "key")
            put(self.root, a[a.index("-out") + 1], "cert")
        if a[:2] == ["update-secureboot-policy", "--new-key"]:
            for path in pl4.UBUNTU_KEY:
                put(self.root, path, "ubuntu key")
        if a[:2] == ["dkms", "install"] and self.signs_with:
            log(f"Signing module /var/lib/dkms/surface-companion-pl4/1.0\nPublic certificate (MOK): {self.signs_with}")
        if a[:1] == ["modprobe"] and len(a) > 1 and a[1] == pl4.MOD_NAME:     # the module loads and reports itself
            if self.rejects:
                raise RuntimeError("modprobe failed (1): modprobe: ERROR: could not insert 'surface_pl4': "
                                   "Key was rejected by service")
            limit = int(sysfs.read(pl4.MOD_OPTIONS).split("current_limit=")[1])
            put(self.root, f"{pl4.MOD_PARAMS}/current_limit", str(limit))
            put(self.root, f"{pl4.MOD_PARAMS}/original_value", str(self.reg & pl4.FIELD_MASK))
        self.calls.append(a)


@pytest.fixture
def m(root, monkeypatch):
    mach = Machine(root)
    monkeypatch.setattr(sysfs, "run", mach.run)
    monkeypatch.setattr(pl4, "sh", mach.sh)
    return mach


def rows(c):
    return {r["id"]: r for r in fixes.evaluate(c)}


def silent(_):
    pass


# ------------------------------------------------------------------ the arithmetic

def test_only_bits_12_to_0_change_and_everything_else_is_kept():
    assert pl4.new_value(0x4078, 30) == 0x40F0
    assert pl4.new_value(0x7FFF_E000 | 0x78, 30) == 0x7FFF_E000 | 0xF0
    assert pl4.new_value(0x78, 15) == 0x78


def test_the_limit_is_clamped_to_15_to_40_watts():
    assert pl4.new_value(0, 5) == 15 * 8 and pl4.new_value(0, 400) == 40 * 8
    assert [pl4.watts_from({"choice": x}) for x in ("30", "1", "99", "abc", " 25 ")] == [30, 15, 40, 35, 25]
    assert pl4.watts_from({}) == pl4.WATTS_DEFAULT == 35


def test_a_locked_register_is_never_changed():
    with pytest.raises(RuntimeError, match="locked"):
        pl4.new_value(0x8000_0078, 30)


# ------------------------------------------------------------------ when it is offered

def test_secure_boot_off_offers_only_the_msr_tools_fix_and_applies_it_by_itself_at_the_default_limit(root, m):
    r = rows(ctx())
    assert "pl4-current-limit" in r and "pl4-current-limit-module" not in r
    assert r["pl4-current-limit"]["level"] == "recommended" and r["pl4-current-limit"]["status"] == "available"
    assert "hotter" in r["pl4-current-limit"]["summary"] and "dmesg" in r["pl4-current-limit"]["note"]
    assert [c["id"] for c in r["pl4-current-limit"]["choices"]][0] == "35"
    planned = {x["id"] for x, _ in auto.plan(fixes.evaluate(ctx()), auto.blank())}
    assert "pl4-current-limit" in planned and "pl4-current-limit-module" not in planned


def test_secure_boot_on_offers_the_signed_module_instead(root, m):
    m.sb = "enabled"
    r = rows(ctx())
    assert "pl4-current-limit-module" in r and "pl4-current-limit" not in r
    assert "Security > Secure Boot > Change configuration" in r["pl4-current-limit-module"]["note"]
    assert "No enrolled signing key" in r["pl4-current-limit-module"]["note"]


def test_kernel_lockdown_counts_even_if_mokutil_says_nothing(root, m):
    put(root, "/sys/kernel/security/lockdown", "none [integrity] confidentiality")
    assert "pl4-current-limit-module" in rows(ctx())


def test_other_models_and_other_cpus_are_left_alone(root, m):
    assert not {k for k in rows(ctx("Surface Laptop 3", "laptop")) if k.startswith("pl4")}
    assert not {k for k in rows(ctx(cpu="amd")) if k.startswith("pl4")}


# ------------------------------------------------------------------ way 1: msr-tools and the service

def test_apply_changes_only_the_limit_and_writes_the_boot_and_resume_service(root, m):
    c = ctx()
    from surface_companion.fixes.base import run_fix
    run_fix(fixes.get("pl4-current-limit"), c, silent)
    assert m.reg == DEFAULT_REG                                      # bit 14 kept, field 280 = 35 W
    assert (root / "etc/surface-companion/pl4.conf").read_text().endswith(f"WATTS={pl4.WATTS_DEFAULT}\n")
    unit = (root / "etc/systemd/system/surface-pl4.service").read_text()
    assert unit.startswith(MARK) and "After=suspend.target hibernate.target" in unit
    assert "WantedBy=multi-user.target suspend.target hibernate.target" in unit and "Type=oneshot" in unit
    assert (root / "etc/modules-load.d/msr.conf").read_text() == MARK + "msr\n"
    script = root / "usr/lib/surface-companion/pl4-apply"
    assert script.read_text().startswith("#!/bin/sh\n" + MARK) and os.access(script, os.X_OK)
    assert ["modprobe", "msr"] in m.calls and ["systemctl", "daemon-reload"] in m.calls
    assert ["systemctl", "enable", "surface-pl4.service"] in m.calls
    assert rows(c)["pl4-current-limit"]["status"] == "applied"
    assert f"0x{DEFAULT_REG:x}" in rows(c)["pl4-current-limit"]["note"]
    assert f"Set to {pl4.WATTS_DEFAULT} W" in rows(c)["pl4-current-limit"]["note"]


def test_the_chosen_wattage_is_used_and_the_original_is_saved_once(root, m):
    from surface_companion.fixes.base import run_fix
    run_fix(fixes.get("pl4-current-limit"), ctx(options={"choice": "35"}), silent)
    assert m.reg == 0x4000 | 35 * 8
    assert (root / "var/lib/surface-companion/pl4-original").read_text() == "0x4078\n"
    pl4._save_original(0x1234, silent)                              # a second change never overwrites it
    assert (root / "var/lib/surface-companion/pl4-original").read_text() == "0x4078\n"


def test_with_secure_boot_on_nothing_is_attempted(root, m):
    m.sb = "enabled"
    with pytest.raises(RuntimeError, match="Secure Boot to “None”"):
        pl4._wr_apply(ctx(), silent)
    assert m.writes == [] and not (root / "etc/systemd/system/surface-pl4.service").exists()


def test_a_locked_register_aborts_before_any_file_is_written(root, m):
    m.reg = 0x8000_0078
    with pytest.raises(RuntimeError, match="locked"):
        pl4._wr_apply(ctx(), silent)
    assert m.writes == [] and not (root / "etc/surface-companion").exists()
    assert not (root / "var/lib/surface-companion/pl4-original").exists()


def test_msr_tools_is_installed_first_when_missing(root, m):
    m.tools = False
    pl4._wr_apply(ctx(), silent)
    assert ["apt-get", "install", "-y", "msr-tools"] in m.calls and m.reg == DEFAULT_REG


def test_a_failure_part_way_leaves_nothing_behind(root, m, monkeypatch):
    def boom(argv, log, timeout=300):
        if argv[0] == pl4.SCRIPT:
            raise RuntimeError("wrmsr failed (1)")
        m.calls.append(list(argv))
    monkeypatch.setattr(pl4, "sh", boom)
    with pytest.raises(RuntimeError, match="wrmsr failed"):
        pl4._wr_apply(ctx(), silent)
    assert not (root / "etc/systemd/system/surface-pl4.service").exists()
    assert not (root / "usr/lib/surface-companion/pl4-apply").exists()


def test_a_write_that_does_not_stick_is_reported(root, m, monkeypatch):
    from surface_companion.fixes.base import run_fix
    monkeypatch.setattr(pl4, "sh", lambda argv, log, timeout=300: None)    # the service ran; the register didn't change
    with pytest.raises(RuntimeError, match="checking afterwards"):
        run_fix(fixes.get("pl4-current-limit"), ctx(), silent)


def test_revert_puts_the_original_limit_back_and_removes_only_our_files(root, m):
    pl4._wr_apply(ctx(), silent)
    put(root, "/etc/surface-companion/mine.txt", "keep")
    pl4._wr_revert(ctx(), silent)
    assert m.reg == FIRMWARE
    for f in ("etc/surface-companion/pl4.conf", "etc/systemd/system/surface-pl4.service",
              "usr/lib/surface-companion/pl4-apply", "etc/modules-load.d/msr.conf", "var/lib/surface-companion/pl4-original"):
        assert not (root / f).exists(), f
    assert (root / "etc/surface-companion/mine.txt").exists()
    assert rows(ctx())["pl4-current-limit"]["status"] == "available"


def test_revert_keeps_other_bits_that_changed_since(root, m):
    pl4._wr_apply(ctx(), silent)
    m.reg |= 1 << 20                                                # something else changed another bit meanwhile
    pl4._wr_revert(ctx(), silent)
    assert m.reg == FIRMWARE | (1 << 20)


def test_revert_without_a_saved_original_says_a_restart_restores_it(root, m):
    pl4._wr_apply(ctx(), silent)
    (root / "var/lib/surface-companion/pl4-original").unlink()
    lines = []
    pl4._wr_revert(ctx(), lines.append)
    assert any("restart restores the firmware default" in ln for ln in lines) and m.reg == DEFAULT_REG


def test_a_msr_conf_you_wrote_is_neither_replaced_nor_removed(root, m):
    put(root, "/etc/modules-load.d/msr.conf", "msr\n")
    pl4._wr_apply(ctx(), silent)
    pl4._wr_revert(ctx(), silent)
    assert (root / "etc/modules-load.d/msr.conf").read_text() == "msr\n"


def test_the_two_ways_exclude_each_other(root, m):
    pl4._wr_apply(ctx(), silent)
    m.sb = "enabled"
    r = rows(ctx())
    assert r["pl4-current-limit"]["status"] == "applied"
    assert "Secure Boot has been turned on since" in r["pl4-current-limit"]["note"]


# ------------------------------------------------------------------ the script itself, run for real with fake msr-tools

@pytest.fixture
def real_script(tmp_path):
    """The shipped shell script, with stand-ins for rdmsr, wrmsr and modprobe that use a file as the register."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    reg = tmp_path / "reg"
    (bin_ / "rdmsr").write_text(f'#!/bin/sh\ncat "{reg}"\n')
    (bin_ / "wrmsr").write_text(f'#!/bin/sh\n[ -e "{tmp_path}/ignore" ] || printf "%x\\n" "$3" | sed "s/^0x//" > "{reg}"\n')
    (bin_ / "modprobe").write_text("#!/bin/sh\nexit 0\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    conf = tmp_path / "pl4.conf"
    script = tmp_path / "pl4-apply"
    script.write_text(pl4.SCRIPT_BODY.replace("/etc/surface-companion/pl4.conf", str(conf)))
    script.chmod(0o755)

    def run(value, watts="30"):
        reg.write_text(f"{value:x}\n")
        conf.write_text(f"WATTS={watts}\n")
        env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"}
        r = subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, env=env)
        return r, int(reg.read_text().strip(), 16)
    run.ignore = tmp_path / "ignore"
    return run


def test_script_changes_only_the_limit_field(real_script):
    r, reg = real_script(0x4078)
    assert r.returncode == 0, r.stderr
    assert reg == 0x40F0 and "30 W" in r.stdout


def test_script_keeps_high_bits_and_follows_the_configured_watts(real_script):
    r, reg = real_script(0x7FFF_E078, "25")
    assert r.returncode == 0 and reg == 0x7FFF_E000 | 200


@pytest.mark.parametrize("watts,field", [("5", 120), ("90", 320), ("junk", pl4.WATTS_DEFAULT * 8), ("", pl4.WATTS_DEFAULT * 8)])
def test_script_clamps_a_bad_config(real_script, watts, field):
    r, reg = real_script(0x78, watts)
    assert r.returncode == 0 and reg == field


def test_script_refuses_a_locked_register(real_script):
    r, reg = real_script(0x8000_0078)
    assert r.returncode == 1 and "locked" in r.stderr and reg == 0x8000_0078


def test_script_fails_loudly_when_the_write_does_not_stick(real_script):
    real_script.ignore.write_text("")
    r, reg = real_script(0x78)
    assert r.returncode == 1 and "after the write" in r.stderr and reg == 0x78


# ------------------------------------------------------------------ way 2: the signed module

def with_key(root, m):
    m.sb, m.enrolled = "enabled", True
    put(root, "/var/lib/dkms/mok.key", "k")
    put(root, "/var/lib/dkms/mok.pub", "c")
    (root / "lib/modules/7.3.6-1-surface/build").mkdir(parents=True)


def test_the_module_is_built_signed_loaded_and_configured(root, m):
    from surface_companion.fixes.base import run_fix
    with_key(root, m)
    run_fix(fixes.get("pl4-current-limit-module"), ctx(options={"choice": "35"}), silent)
    src = root / "usr/src/surface-companion-pl4-1.0"
    assert (src / "surface_pl4.c").read_text() == pl4.MODULE_C and (src / "dkms.conf").read_text().startswith(MARK)
    assert ["dkms", "add", "-m", "surface-companion-pl4", "-v", "1.0"] in m.calls
    assert ["dkms", "install", "-m", "surface-companion-pl4", "-v", "1.0"] in m.calls
    assert (root / "etc/modprobe.d/surface-companion-pl4.conf").read_text() == MARK + "options surface_pl4 current_limit=280\n"
    assert (root / "etc/modules-load.d/surface-companion-pl4.conf").read_text() == MARK + "surface_pl4\n"
    assert ["modprobe", "surface_pl4"] in m.calls
    assert (root / "var/lib/surface-companion/pl4-original").read_text() == "0x78\n"
    assert rows(ctx())["pl4-current-limit-module"]["status"] == "applied"
    assert "limit 35 W" in rows(ctx())["pl4-current-limit-module"]["note"]


def test_the_module_is_not_built_without_an_enrolled_key(root, m):
    m.sb = "enabled"
    put(root, "/var/lib/dkms/mok.key", "k")
    put(root, "/var/lib/dkms/mok.pub", "c")                          # a key exists but the firmware doesn't know it
    with pytest.raises(RuntimeError, match="One restart is needed"):
        pl4._mod_apply(ctx(), silent)
    assert not (root / "usr/src").exists() and not [c for c in m.calls if c[0] in ("dkms", "modprobe")]


def test_without_any_key_one_is_made_and_queued_for_the_blue_screen(root, m):
    m.sb = "enabled"
    with pytest.raises(RuntimeError, match="Enroll MOK.*password surface"):
        pl4._mod_apply(ctx(), silent)
    made = [c for c in m.calls if c[0] == "openssl"]
    assert made and pl4.DKMS_KEY[0] in made[0] and pl4.DKMS_KEY[1] in made[0]
    imp = [c for c in m.calls if c[:2] == ["mokutil", "--import"]]
    assert imp == [["mokutil", "--import", pl4.DKMS_KEY[1], "--hash-file", pl4.KEY_HASH]]
    assert not (root / "var/lib/surface-companion/mok-password-hash").exists()        # the hash isn't kept around
    assert not [c for c in m.calls if c[0] == "dkms"]


def test_a_key_already_waiting_for_enrolment_is_not_queued_twice(root, m):
    m.sb, m.queued = "enabled", True
    put(root, "/var/lib/dkms/mok.key", "k")
    put(root, "/var/lib/dkms/mok.pub", "c")
    with pytest.raises(RuntimeError, match="One restart is needed"):
        pl4._mod_apply(ctx(), silent)
    assert not [c for c in m.calls if c[:2] == ["mokutil", "--import"]] and not [c for c in m.calls if c[0] == "openssl"]
    assert "waiting for that restart" in rows(ctx())["pl4-current-limit-module"]["note"]


UBUNTU = 'ID=ubuntu\nID_LIKE=debian\nVERSION_ID="26.04"\n'


def test_on_ubuntu_another_enrolled_key_is_no_use_so_ubuntus_own_is_queued(root, m):
    """What a Surface Book 2 hit: the app's own key was enrolled, DKMS signed with Ubuntu's, "Key was rejected"."""
    from surface_companion.fixes.base import run_fix
    put(root, "/etc/os-release", UBUNTU)
    for path in (*pl4.DKMS_KEY, *pl4.UBUNTU_KEY):
        put(root, path, "k")
    (root / "lib/modules/7.3.6-1-surface/build").mkdir(parents=True)
    m.sb, m.enrolled = "enabled", {pl4.DKMS_KEY[1]}
    assert pl4.enrolled_key() is None
    with pytest.raises(RuntimeError, match="Enroll MOK"):
        pl4._mod_apply(ctx(), silent)
    assert [c[2] for c in m.calls if c[:2] == ["mokutil", "--import"]] == [pl4.UBUNTU_KEY[1]]
    assert not [c for c in m.calls if c[0] in ("openssl", "dkms", "modprobe")]
    m.enrolled.add(pl4.UBUNTU_KEY[1])                                    # the blue screen, then apply again
    run_fix(fixes.get("pl4-current-limit-module"), ctx(), silent)
    assert ["modprobe", "surface_pl4"] in m.calls


def test_on_ubuntu_a_missing_key_is_made_by_ubuntus_own_tool(root, m):
    put(root, "/etc/os-release", UBUNTU)
    m.sb, m.ubuntu_tool = "enabled", True
    with pytest.raises(RuntimeError, match="One restart is needed"):
        pl4._mod_apply(ctx(), silent)
    assert ["update-secureboot-policy", "--new-key"] in m.calls and not [c for c in m.calls if c[0] == "openssl"]
    assert [c[2] for c in m.calls if c[:2] == ["mokutil", "--import"]] == [pl4.UBUNTU_KEY[1]]


def test_dkms_settings_decide_the_key(root, m):
    put(root, "/etc/os-release", UBUNTU)
    assert pl4.dkms_key() == pl4.UBUNTU_KEY
    put(root, "/etc/dkms/framework.conf", "# mok_signing_key=\"/not/this\"\nmok_signing_key=\"/k/private\"\n")
    put(root, "/etc/dkms/framework.conf.d/own.conf", "mok_certificate='/k/cert.der'  # mine\n")
    assert pl4.dkms_key() == ("/k/private", "/k/cert.der")
    put(root, "/etc/dkms/framework.conf.d/own.conf", "mok_certificate=/k/${kernelver}.der\n")
    assert pl4.dkms_key() == ("/k/private", pl4.UBUNTU_KEY[1])          # can't work that one out: DKMS will say


def test_the_key_dkms_says_it_used_has_to_be_enrolled(root, m):
    with_key(root, m)
    put(root, "/elsewhere/cert.der", "c")
    m.enrolled, m.signs_with = {pl4.DKMS_KEY[1]}, "/elsewhere/cert.der"
    with pytest.raises(RuntimeError, match="Enroll MOK"):
        pl4._mod_apply(ctx(), silent)
    assert [c[2] for c in m.calls if c[:2] == ["mokutil", "--import"]] == ["/elsewhere/cert.der"]
    assert ["modprobe", "surface_pl4"] not in m.calls and not (root / "usr/src/surface-companion-pl4-1.0").exists()


def test_a_refused_module_says_who_signed_it(root, m):
    with_key(root, m)
    m.rejects = True
    with pytest.raises(RuntimeError, match="Secure Boot refused the driver, signed by .DKMS module signing key"):
        pl4._mod_apply(ctx(), silent)
    assert not (root / "usr/src/surface-companion-pl4-1.0").exists()


def test_the_module_needs_kernel_headers(root, m):
    with_key(root, m)
    shutil.rmtree(root / "lib/modules")
    with pytest.raises(RuntimeError, match="kernel headers"):
        pl4._mod_apply(ctx(), silent)


def test_a_module_that_did_not_load_is_cleaned_up(root, m, monkeypatch):
    with_key(root, m)
    real = m.sh

    def failing(argv, log, timeout=300):
        if argv[:2] == ["modprobe", "surface_pl4"]:
            raise RuntimeError("modprobe failed (1)")
        real(argv, log, timeout)
    monkeypatch.setattr(pl4, "sh", failing)
    with pytest.raises(RuntimeError, match="modprobe failed"):
        pl4._mod_apply(ctx(), silent)
    assert not (root / "etc/modprobe.d/surface-companion-pl4.conf").exists()
    assert not (root / "usr/src/surface-companion-pl4-1.0/surface_pl4.c").exists()
    assert ["dkms", "remove", "-m", "surface-companion-pl4", "-v", "1.0", "--all"] in m.calls


def test_module_revert_removes_what_it_made(root, m):
    with_key(root, m)
    pl4._mod_apply(ctx(), silent)
    shutil.rmtree(root / "sys/module")                               # unloading removes the module's sysfs entries
    pl4._mod_revert(ctx(), silent)
    for f in ("etc/modprobe.d/surface-companion-pl4.conf", "etc/modules-load.d/surface-companion-pl4.conf",
              "usr/src/surface-companion-pl4-1.0", "var/lib/surface-companion/pl4-original"):
        assert not (root / f).exists(), f


def test_the_module_source_only_touches_bits_12_to_0_and_respects_the_lock():
    c = pl4.MODULE_C
    assert "FIELD_MASK 0x1FFFULL" in c and "(cur & ~FIELD_MASK) | (want & FIELD_MASK)" in c
    assert "if (cur & LOCK_BIT)" in c and "return -EPERM" in c
    assert 'dmi_match(DMI_PRODUCT_NAME, "Surface Book 2")' in c and "current_limit < 120 || current_limit > 320" in c
    assert "PM_POST_SUSPEND" in c and "PM_POST_HIBERNATION" in c


KBUILD = Path(f"/usr/lib/modules/{os.uname().release}/build")


@pytest.mark.skipif(not (KBUILD / "Makefile").exists() or not shutil.which("make") or not shutil.which("gcc"),
                    reason="needs the running kernel's headers and a compiler")
def test_the_module_compiles_without_warnings(tmp_path):
    """Compile only; the module is never loaded here."""
    (tmp_path / "surface_pl4.c").write_text(pl4.MODULE_C)
    (tmp_path / "Makefile").write_text(pl4.MODULE_MAKEFILE)
    r = subprocess.run(["make", "-C", str(KBUILD), f"M={tmp_path}", "KCFLAGS=-Werror", "modules"],
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    assert (tmp_path / "surface_pl4.ko").exists()
    assert "surface_pl4.c" not in "\n".join(ln for ln in (r.stdout + r.stderr).splitlines() if "warning" in ln.lower())


# ------------------------------------------------------------------ the optional kernel argument

def test_msr_allow_writes_is_a_separate_opt_in_and_needs_a_restart(root, m, monkeypatch):
    monkeypatch.setattr(pl4.bootloader, "can_manage", lambda: True)
    monkeypatch.setattr(pl4.bootloader, "in_use", lambda a: False)
    monkeypatch.setattr(pl4.bootloader, "in_config", lambda a: False)
    r = rows(ctx())["pl4-msr-allow-writes"]
    assert r["level"] == "optional" and r["reboot"] and "unrecognized MSR" in r["summary"]
    added = []
    monkeypatch.setattr(pl4.bootloader, "add", lambda arg, log: added.append(arg))
    fixes.get("pl4-msr-allow-writes").apply(ctx(), silent)
    assert added == ["msr.allow_writes=on"]
    m.sb = "enabled"
    assert "pl4-msr-allow-writes" not in rows(ctx())                  # pointless under lockdown


# ------------------------------------------------------------------ first-run setup

def summary(fx):
    return {"assessment": {"level": "supported"}, "distro": {"family": "debian"}, "system": {"repo": True},
            "components": [], "kernel": {"installed": "x"}, "book": {}, "updates": [],
            "recommended_fixes": [r for r in fx if r["level"] == "recommended"],
            "optional_fixes": [r for r in fx if r["level"] != "recommended"]}


def test_setup_ticks_the_limit_fix_and_marks_it_as_hot(root, m):
    opt = [r for r in fixes.evaluate(ctx()) if r["status"] == "available"]
    items = welcome.setup_items(summary(opt))
    pl = [i for i in items if i["id"] == "fix-pl4-current-limit"]
    assert len(pl) == 1 and not pl[0].get("optional") and pl[0]["heat"] and "hotter" in pl[0]["why"]
    assert welcome.ticks(items, {})["fix-pl4-current-limit"]
    m.sb = "enabled"
    opt = [r for r in fixes.evaluate(ctx()) if r["status"] == "available"]
    assert [i["id"] for i in welcome.setup_items(summary(opt)) if "pl4" in i["id"] and "allow" not in i["id"]] == ["fix-pl4-current-limit-module"]


def test_the_background_run_waits_for_the_key_instead_of_failing(root, m):
    from surface_companion.fixes.base import WaitingForUser
    m.sb = "enabled"
    st = auto.blank()
    row = next(r for r in fixes.evaluate(ctx()) if r["id"] == "pl4-current-limit-module")
    assert row["level"] == "recommended"

    def evaluate(_ctx):
        return [row]

    def boom(fix, c, log):
        raise WaitingForUser("restart first")
    import surface_companion.fixes.auto as a
    path = root / "autofix.json"
    a.save(path, st)
    orig = a.run_fix
    a.run_fix = boom
    try:
        for _ in range(3):
            ev = a.run(ctx(), "system", path, lambda _l: None, evaluate=evaluate, get=lambda i: None, conflict_for=lambda i, c: "")
    finally:
        a.run_fix = orig
    after = a.load(path)
    assert after["failures"] == {} and [h["event"] for h in after["history"]] == ["waiting"]
