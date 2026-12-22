from surface_companion import diag, parity, systemtest
from surface_companion.device import Device
from surface_companion.pkg import distro as dist

BOOK = Device(model="Surface Book 2", family="book", kernel="7.3.10-1-surface", surface_kernel=True, is_surface=True)
LAPTOP = Device(model="Surface Laptop 3", family="laptop", kernel="7.3.10-1-surface", surface_kernel=True, is_surface=True)


def res(**kw):
    return {k: {"id": k, "title": k, "status": v, "detail": f"{k} is {v}", "hint": "", "goto": None} for k, v in kw.items()}


def test_items_apply_by_model():
    ids = {i.id for i in parity.applicable(BOOK)}
    assert {"detach", "attach", "gpu"} <= ids
    assert not ({"detach", "attach", "gpu"} & {i.id for i in parity.applicable(LAPTOP)})
    assert len({i.id for i in parity.ITEMS}) == len(parity.ITEMS)


def test_every_check_a_item_names_exists():
    known = set(systemtest.check_ids())
    for it in parity.ITEMS:
        assert set(it.checks) <= known, it.id


def test_a_no_answer_fails_even_when_the_checks_pass():
    sc = parity.score(BOOK, res(dtx="ok"), {"detach": False})
    row = next(r for r in sc["rows"] if r["id"] == "detach")
    assert row["status"] == parity.FAIL


def test_a_yes_cannot_hide_a_failed_check():
    sc = parity.score(BOOK, res(dtx="fail"), {"detach": True})
    assert next(r for r in sc["rows"] if r["id"] == "detach")["status"] == parity.FAIL


def test_unanswered_question_is_untested_and_percent_counts_only_what_was_tried():
    sc = parity.score(BOOK, res(dtx="ok", dgpu="ok"), {})
    assert next(r for r in sc["rows"] if r["id"] == "detach")["status"] == parity.UNTESTED
    assert next(r for r in sc["rows"] if r["id"] == "boot")["status"] == parity.UNTESTED       # no results for its checks
    sc = parity.score(BOOK, res(dtx="ok", dgpu="ok"), {"detach": True, "attach": True})
    assert sc["percent"] == 100 and sc["counts"][parity.PASS] >= 3


def test_warn_shows_the_reason():
    sc = parity.score(BOOK, res(sleep="warn"), {})
    row = next(r for r in sc["rows"] if r["id"] == "sleep")
    assert row["status"] == parity.WARN and "sleep is warn" in row["why"]
    assert "[WARN]" in parity.report_section(sc)


def test_report_has_every_section_and_no_personal_strings(monkeypatch):
    monkeypatch.setattr(diag, "_kernel_errors", lambda: "i915 error at /home/someone/x mac 00:11:22:33:44:55 serial: ABC123")
    monkeypatch.setattr(diag, "_own_errors", lambda: "(empty)")
    monkeypatch.setattr(diag, "_cmd", lambda argv, keep=40, timeout=20: "ok")
    text = diag.collect(BOOK, dist.Distro(id="ubuntu", family="debian"), {"detach": True}, res(dtx="ok"),
                        [{"id": "x", "status": "applied", "note": ""}])
    for head in ("WINDOWS PARITY", "HEALTH CHECKS", "FIXES", "SLEEP AND HIBERNATE", "SECURE BOOT AND MODULES",
                 "GRAPHICS CARDS", "HARDWARE ERRORS THIS START-UP", "FAILED SERVICES"):
        assert head in text, head
    assert "/home/someone" not in text and "00:11:22" not in text and "ABC123" not in text and "/home/USER/x" in text


def test_report_does_not_carry_the_computer_or_user_name(monkeypatch):
    import socket
    monkeypatch.setenv("USER", "janedoe")
    monkeypatch.setattr(socket, "gethostname", lambda: "Janes-Surface")
    monkeypatch.setattr(diag, "_kernel_errors", lambda: "Janes-Surface kernel: i915 janedoe run-media-janedoe-USB.mount "
                                                         "GPU-1a2b3c4d-1111-2222-3333-123456789abc /run/media/janedoe/x "
                                                         "resume=UUID=9f8e7d6c-0000-1111-2222-333344445555 root=PARTUUID=ab12cd34-05 "
                                                         "/dev/disk/by-uuid/77AA-91BF")
    monkeypatch.setattr(diag, "_own_errors", lambda: "(empty)")
    monkeypatch.setattr(diag, "_cmd", lambda argv, keep=40, timeout=20: "ok")
    text = diag.collect(BOOK, dist.Distro(id="ubuntu", family="debian"), {}, res(dtx="ok"))
    assert "janedoe" not in text and "Janes-Surface" not in text and "1a2b3c4d" not in text
    assert "run-media-USER" in text and "GPU-REDACTED" in text
    assert not any(part in text for part in ("9f8e7d6c", "ab12cd34", "91BF")) and "resume=UUID=REDACTED" in text


def test_report_carries_the_evidence_for_updates_and_gpu_recovery(monkeypatch):
    from surface_companion import actionlog, records, updates
    from surface_companion.hw import book
    records.save(book.GPU_RECORD, {"t": 1700000000, "result": "missing", "message": "not on the PCI bus"})
    updates.save({**updates.load(), "enabled": True, "channel": "beta",
                  "result": {"t": 1700000000, "updated": {}, "errors": ["app: the download failed (503)"], "warnings": []}})
    actionlog.record("$ modprobe nvidia")
    monkeypatch.setattr(diag, "_kernel_errors", lambda: "")
    monkeypatch.setattr(diag, "_own_errors", lambda: "(empty)")
    monkeypatch.setattr(diag, "_cmd", lambda argv, keep=40, timeout=20: "ok")
    text = diag.collect(BOOK, dist.Distro(id="ubuntu", family="debian"), {}, res(dtx="ok"))
    assert "not on the PCI bus" in text and "channel: beta" in text and "app: the download failed (503)" in text
    assert "modprobe nvidia" in text


def test_default_name_and_write(tmp_path):
    assert diag.default_name(BOOK).startswith("surface-companion-report-surface-book-2-")
    p = diag.write(tmp_path / "a" / "r.txt", "hi")
    assert p.read_text() == "hi"


def test_a_tool_that_is_not_installed_is_said_in_words():
    assert diag._cmd(["no-such-tool-here"]) == "(no-such-tool-here is not installed)"
