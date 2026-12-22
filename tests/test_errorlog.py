import json
import os
import socket
import sys
import threading

import pytest

from surface_companion import errorlog


@pytest.fixture(autouse=True)
def logdir(tmp_path, monkeypatch):
    monkeypatch.setenv("SC_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(errorlog, "_seen", set())
    monkeypatch.setattr(errorlog, "on_new", None)
    return tmp_path


def test_scrub_removes_home_folders_user_and_computer_names(monkeypatch):
    monkeypatch.setenv("USER", "janedoe")
    monkeypatch.setattr(socket, "gethostname", lambda: "janes-laptop")
    out = errorlog.scrub("File /home/janedoe/x.py, owner janedoe on janes-laptop; /home/other/y")
    assert "janedoe" not in out and "janes-laptop" not in out and "/home/other" not in out
    assert "/home/USER/x.py" in out and "HOST" in out


def test_scrub_catches_names_joined_to_other_words_but_not_everyday_words(monkeypatch):
    monkeypatch.setenv("USER", "janedoe")
    monkeypatch.setattr(socket, "gethostname", lambda: "surface")
    out = errorlog.scrub("pytest-of-janedoe run-media-janedoe-USB.mount surface-dtx-daemon on surface")
    assert "janedoe" not in out and "run-media-USER-USB.mount" in out
    assert "surface-dtx-daemon" in out and out.endswith("on HOST")


def test_record_writes_a_json_line_with_the_traceback_and_scrubs_it(monkeypatch):
    monkeypatch.setenv("USER", "janedoe")
    try:
        raise ValueError("bad value in /home/janedoe/file")
    except ValueError as e:
        errorlog.record("window: test", exc=e)
    [e] = errorlog.entries()
    assert e["level"] == "error" and "ValueError" in e["trace"] and "janedoe" not in json.dumps(e)


def test_it_rotates_and_never_raises(logdir, monkeypatch):
    monkeypatch.setattr(errorlog, "MAX_BYTES", 200)
    for i in range(10):
        errorlog.record("x", f"problem number {i} " + "y" * 50, level="warning")
    assert (logdir / "errors.log.1").exists()
    monkeypatch.setenv("SC_LOG_DIR", "/proc/definitely/not/writable")
    errorlog.record("x", "still fine")                     # must not raise


def test_only_a_new_kind_of_error_calls_the_window(monkeypatch):
    heard = []
    monkeypatch.setattr(errorlog, "on_new", heard.append)
    for n in (1, 2, 3):
        errorlog.record("daemon: job", f"failed after {n} tries", exc=RuntimeError(f"failed after {n} tries"))
    errorlog.record("daemon: job", "other", exc=KeyError("other"))
    errorlog.record("daemon: job", "only a warning", exc=OSError("w"), level="warning")
    assert len(heard) == 2                                 # numbers don't make a new kind; warnings stay quiet


def test_hooks_catch_errors_in_threads_and_the_main_thread(monkeypatch):
    monkeypatch.setattr(sys, "excepthook", sys.__excepthook__)
    monkeypatch.setattr(threading, "excepthook", threading.__excepthook__)
    errorlog.install_hooks("window")

    def boom():
        raise RuntimeError("in a thread")
    t = threading.Thread(target=boom, name="worker")
    t.start()
    t.join()
    sys.excepthook(KeyError, KeyError("main"), None)
    sources = [e["source"] for e in errorlog.entries()]
    assert any("thread worker" in s for s in sources) and "window" in sources


def test_render_summary_and_clear(logdir):
    assert errorlog.render([]) == "No errors have been recorded."
    errorlog.record("a", "one", level="warning")
    errorlog.record("b", "two", exc=ValueError("two"))
    s = errorlog.summary()
    assert s["count"] == 2 and s["errors"] == 1
    assert "[warning] a: one" in errorlog.render(errorlog.entries())
    errorlog.clear()
    assert errorlog.entries() == []


def test_the_diagnostics_bundle_carries_the_error_log_and_the_action_log(tmp_path, monkeypatch):
    import tarfile
    from types import SimpleNamespace
    from surface_companion import actionlog, actions, sysfs
    monkeypatch.setattr(sysfs, "run", lambda argv, **kw: SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(actions, "fast_state", lambda: {})
    errorlog.record("daemon: job", "the update failed", level="warning")
    actionlog.record("asked: apply_fix {}")
    out = tmp_path / "out"
    lines = []
    actions.diagnostics(lines.append, out)
    archive = next(out.glob("surface-diagnostics-*.tar.gz"))
    with tarfile.open(archive) as t:
        names = {m.name.split("/")[-1] for m in t.getmembers()}
        assert {"errors.txt", "actions.log"} <= names
        errors = next(t.extractfile(m).read().decode() for m in t.getmembers() if m.name.endswith("errors.txt"))
    assert "the update failed" in errors
