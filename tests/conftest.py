import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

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
    def no_wait(*a, **k):
        return True
    no_wait.real = auto.wait_for_package_manager             # tests of the real wait use this
    monkeypatch.setattr(auto, "wait_for_package_manager", no_wait)
