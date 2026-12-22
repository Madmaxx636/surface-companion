"""The speaker auto-mute fix: it has to survive a sound card that shows up after its unit starts."""
import os
import subprocess

from conftest import put
from surface_companion import fixes, sysfs
from surface_companion.fixes import base as fixbase, catalog

from test_general_fixes import Sys, ctx


def test_apply_writes_a_unit_and_a_script_and_an_old_unit_alone_needs_repair(root, monkeypatch):
    w = Sys(monkeypatch, tools=("amixer",))
    catalog._automute_apply(ctx(), lambda l: None)
    assert fixbase.is_managed(catalog.AUTOMUTE_UNIT) and fixbase.is_managed(catalog.AUTOMUTE_SCRIPT)
    assert catalog._automute_detect(ctx()) == "applied"
    unit = (root / catalog.AUTOMUTE_UNIT.lstrip("/")).read_text()
    assert f"ExecStart={catalog.AUTOMUTE_SCRIPT}" in unit and "Type=simple" in unit      # boot does not wait on it
    assert ["systemctl", "restart", "surface-companion-automute.service"] in w.runs
    script = (root / catalog.AUTOMUTE_SCRIPT.lstrip("/")).read_text()
    assert script.startswith("#!/bin/sh\n" + fixbase.MARK)
    (root / catalog.AUTOMUTE_SCRIPT.lstrip("/")).unlink()                               # what 0.20.0 installed
    assert catalog._automute_detect(ctx()) == "available"


def test_revert_removes_both_files(root, monkeypatch):
    Sys(monkeypatch, tools=("amixer",))
    catalog._automute_apply(ctx(), lambda l: None)
    catalog._automute_revert(ctx(), lambda l: None)
    assert not (root / catalog.AUTOMUTE_UNIT.lstrip("/")).exists()
    assert not (root / catalog.AUTOMUTE_SCRIPT.lstrip("/")).exists()


def test_the_fix_stays_listed_when_it_is_installed_but_the_card_is_not_up_yet(root, monkeypatch):
    Sys(monkeypatch, tools=())
    fix = fixes.get("audio-automute")
    assert not fix.applies(ctx())
    put(root, catalog.AUTOMUTE_UNIT, fixbase.MARK + "[Service]\n")
    assert fix.applies(ctx())


def test_it_looks_at_every_card_not_only_the_first(root, monkeypatch):
    w = Sys(monkeypatch, tools=("amixer",))
    put(root, "/proc/asound/card0/id", "HDMI")
    put(root, "/proc/asound/card1/id", "PCH")

    def run(argv, timeout=10, **kw):
        w.runs.append(list(argv))
        return subprocess.CompletedProcess(argv, 0 if argv[:3] == ["amixer", "-c", "1"] else 1, "", "")
    monkeypatch.setattr(sysfs, "run", run)
    assert catalog._automute_present(ctx())


def _run_script(tmp_path, amixer_body, cards=("card0",), tries="3"):
    fake = tmp_path / "amixer"
    fake.write_text("#!/bin/sh\n" + amixer_body)
    fake.chmod(0o755)
    asound = tmp_path / "asound"
    asound.mkdir(exist_ok=True)
    for c in cards:
        (asound / c).mkdir(exist_ok=True)
    script = tmp_path / "automute.sh"
    script.write_text(catalog._automute_script(str(fake)))
    return subprocess.run(["/bin/sh", str(script), tries], env={**os.environ, "SC_ASOUND": str(asound)},
                          capture_output=True, text=True, timeout=20)


def test_the_script_keeps_trying_until_the_card_answers(tmp_path):
    body = (f'echo "$2" >> {tmp_path}/calls\n'
            f'[ "$(wc -l < {tmp_path}/calls)" -ge 2 ]\n')                        # fails once, then works
    r = _run_script(tmp_path, body)
    assert r.returncode == 0
    assert (tmp_path / "calls").read_text().split() == ["0", "0"]


def test_the_script_tries_each_card_and_gives_up_with_a_reason(tmp_path):
    r = _run_script(tmp_path, f'echo "$2" >> {tmp_path}/calls\nexit 1\n', cards=("card0", "card1"), tries="2")
    assert r.returncode == 1 and "No sound card" in r.stderr
    assert (tmp_path / "calls").read_text().split() == ["0", "1", "0", "1"]
