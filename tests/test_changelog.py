import io
import json

import pytest

from surface_companion import changelog

NOTES = "# Changelog\n\n## 0.2.0\n\n- Second\n\n## 0.1.0\n\n- First\n"


def test_app_history_is_split_by_version():
    h = changelog.parse_app(NOTES)
    assert [e["version"] for e in h] == ["0.2.0", "0.1.0"] and h[1]["notes"] == "- First"


def test_the_shipped_changelog_parses_and_starts_with_the_current_version():
    from surface_companion import __version__
    h = changelog.app_history()
    assert h and h[0]["version"] in (__version__, "Unreleased")


REL = [{"tag_name": "debian-7.3.9-1", "published_at": "2026-12-17T10:00:00Z"},
       {"tag_name": "debian-7.3.9-2", "published_at": "2026-12-18T10:00:00Z"},
       {"tag_name": "arch-7.3.9-2", "published_at": "2026-12-18T10:00:00Z"},
       {"tag_name": "debian-7.2.1-1", "published_at": "2026-11-01T10:00:00Z"}]
COM = [{"title": "patches/v7.3: Update to v7.3.9", "date": "2026-12-17T08:00:00Z"},
       {"title": "patches/v6.12: Update to v6.12.1", "date": "2026-12-17T08:00:00Z"},
       {"title": "Update Fedora kernels to v7.3.9", "date": "2026-12-17T08:00:00Z"},
       {"title": "Merge pull request #1 from x/y", "date": "2026-12-17T08:30:00Z"},
       {"title": "configs: Enable a driver", "date": "2026-12-18T09:00:00Z"},
       {"title": "Old thing", "date": "2026-10-01T00:00:00Z"}]


def test_commits_go_under_the_first_release_after_them_and_noise_is_dropped():
    g = changelog.group(REL, COM)
    assert [r["version"] for r in g] == ["7.3.9-2", "7.3.9-1", "7.2.1-1"]
    assert g[1]["changes"] == ["patches/v7.3: Update to v7.3.9"]
    assert g[0]["changes"] == ["configs: Enable a driver"]


def test_kernel_history_is_cached_and_survives_no_connection(tmp_path):
    calls = []

    def opener(req, timeout=0):
        calls.append(req.full_url)
        body = REL if "releases" in req.full_url else [{"commit": {"message": c["title"], "committer": {"date": c["date"]}}} for c in COM]
        return io.BytesIO(json.dumps(body).encode())
    cache = tmp_path / "c.json"
    first = changelog.kernel_history(opener, now=lambda: 1000, cache=cache)
    assert first["releases"] and not first["stale"]
    n = len(calls)
    changelog.kernel_history(opener, now=lambda: 2000, cache=cache)          # fresh: no new requests
    assert len(calls) == n

    def offline(req, timeout=0):
        raise OSError("no network")
    old = changelog.kernel_history(offline, now=lambda: 10**7, cache=cache)
    assert old["stale"] and old["releases"] == first["releases"]
    with pytest.raises(OSError):
        changelog.kernel_history(offline, now=lambda: 10**7, cache=tmp_path / "none.json")


def test_kernel_text_marks_the_running_kernel_and_a_stale_list():
    h = {"releases": [{"version": "7.3.9-1", "date": "2026-12-17T10:00:00Z", "changes": ["x"]},
                      {"version": "7.3.6-1", "date": "2026-11-23T10:00:00Z", "changes": []}], "stale": True}
    t = changelog.kernel_text(h, "7.3.9-1-surface")
    assert "<- running now" in t and "No connection" in t and "Packaging only" in t
