import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _block_password_prompts():
    """Tests run as a real person on a real desktop: nothing they do may reach systemd, pkexec or sudo, which would
    open a password window. Stand-ins go first on PATH for the whole run, so background threads that outlive a
    test are covered too. Asking systemd a question (is-active and the like) still works."""
    import os
    import shutil
    import tempfile
    shims = Path(tempfile.mkdtemp(prefix="sc-test-bin-"))
    real = shutil.which("systemctl") or "/bin/false"
    scripts = {
        "systemctl": '#!/bin/sh\nfor a in "$@"; do case "$a" in -*) continue;; is-active|is-enabled|is-failed|show|'
                     f'list-units|list-unit-files|list-timers|cat|status) exec {real} "$@";; *) exit 1;; esac; done\n',
        "pkexec": "#!/bin/sh\nexit 127\n",
        "sudo": "#!/bin/sh\nexit 127\n",
    }
    for name, body in scripts.items():
        (shims / name).write_text(body)
        (shims / name).chmod(0o755)
    os.environ["PATH"] = f"{shims}{os.pathsep}{os.environ['PATH']}"


_block_password_prompts()


def _keep_the_real_home_out_of_it():
    """Set for the whole run, not just per test: a background thread that outlives its test must still write its
    errors, settings and state to a temporary folder, never into the person's own bug log or app settings."""
    import os
    import tempfile
    base = Path(tempfile.mkdtemp(prefix="sc-test-home-"))
    for var in ("SC_LOG_DIR", "SC_STATE_DIR", "XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        os.environ[var] = str(base / var.lower())
    os.environ["SC_ACCENT"] = ""                # the app's own blue, not whatever this desktop has picked


_keep_the_real_home_out_of_it()

from surface_companion import sysfs  # noqa: E402


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A fake filesystem root; everything in the app reads through sysfs.ROOT."""
    monkeypatch.setattr(sysfs, "ROOT", tmp_path)
    return tmp_path


def put(root: Path, path: str, text: str):
    f = root / path.lstrip("/")
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return f


@pytest.fixture(autouse=True)
def _autofix_paths(tmp_path_factory, monkeypatch):
    """Automatic-fix state and lock files go to a temp folder, never /var/lib or /run, and never the real home."""
    from surface_companion.fixes import auto
    d = tmp_path_factory.mktemp("autofix")
    monkeypatch.setattr(auto, "STATE_DIR", d / "state")
    monkeypatch.setattr(auto, "LOCK_PATH", d / "run/fixes.lock")
    monkeypatch.setenv("XDG_STATE_HOME", str(d / "home-state"))
    monkeypatch.setenv("SC_LOG_DIR", str(d / "log"))
    monkeypatch.setenv("SC_STATE_DIR", str(d / "state"))       # records and update state: never the real /var/lib
    def no_wait(*a, **k):
        return True
    no_wait.real = auto.wait_for_package_manager             # tests of the real wait use this
    monkeypatch.setattr(auto, "wait_for_package_manager", no_wait)


@pytest.fixture(autouse=True)
def _private_log_dir(tmp_path_factory, monkeypatch):
    """Errors that tests provoke on purpose must not land in the real person's bug log."""
    monkeypatch.setenv("SC_LOG_DIR", str(tmp_path_factory.mktemp("logs")))
