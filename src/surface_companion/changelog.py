"""What changed: this app's own history, and the linux-surface kernel's.

The app's history is CHANGELOG.md, shipped with the package. The kernel project publishes no release notes, so the
kernel history is its repository's commit titles, grouped under the first Debian release that came after each one.
The kernel list is cached for a few hours so the page still works without a connection.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

from . import records

REPO = "linux-surface/linux-surface"
RELEASES = f"https://api.github.com/repos/{REPO}/releases?per_page=100"
COMMITS = f"https://api.github.com/repos/{REPO}/commits?per_page=100"
CACHE_HOURS = 6
SHOWN = 12                       # how many kernel releases to list
_SKIP = re.compile(r"^(Merge |pkg/\w+: Bump release|Revert \"Merge|autoupdate:)|\b(Arch|Fedora)\b|^pkg/(arch|fedora)", re.I)
PAGES = 3


def _cache_path() -> Path:
    import os
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "surface-companion" / "kernel-changes.json"


# ------------------------------------------------------------------ the app

def app_file() -> Path | None:
    here = Path(__file__).resolve()
    # a source checkout reads its own file first, so it never shows an older installed copy's history
    for p in (here.parents[2] / "CHANGELOG.md", Path("/usr/share/doc/surface-companion/CHANGELOG.md")):
        if p.is_file():
            return p
    return None


def parse_app(text: str) -> list[dict]:
    """[{version, notes}] newest first, from the '## 1.2.3' sections."""
    out = []
    for block in re.split(r"(?m)^## ", text)[1:]:
        head, _, body = block.partition("\n")
        out.append({"version": head.strip(), "notes": body.strip()})
    return out


def app_history() -> list[dict]:
    p = app_file()
    try:
        return parse_app(p.read_text()) if p else []
    except OSError:
        return []


# ------------------------------------------------------------------ the kernel

def group(releases: list[dict], commits: list[dict]) -> list[dict]:
    """Put each commit under the first Debian release published at or after it. Newest release first."""
    rel = sorted(({"version": r["tag_name"].removeprefix("debian-"), "date": r["published_at"]}
                  for r in releases if str(r.get("tag_name", "")).startswith("debian-")), key=lambda r: r["date"])
    for r in rel:
        r["changes"] = []
    oldest = min((c["date"] for c in commits), default="")
    for c in sorted(commits, key=lambda c: c["date"]):
        title = c["title"].strip()
        if not title or _SKIP.search(title):
            continue
        target = next((r for r in rel if r["date"] >= c["date"]), None)
        if target is None:
            continue
        other = re.match(r"patches/v(\d+\.\d+)", title)          # patches for a kernel series this release isn't
        series = ".".join(target["version"].split("-")[0].split(".")[:2])
        if other and other.group(1) != series:
            continue
        target["changes"].append(title.replace("Update Debian kernel to", "Kernel updated to"))
    known = [r for r in rel if r["date"] > oldest]              # older ones: the commits fetched don't reach back that far
    return list(reversed(known))[:SHOWN]


def _get(url: str, opener) -> list:
    req = urllib.request.Request(url, headers={"User-Agent": "surface-companion", "Accept": "application/vnd.github+json"})
    with opener(req, timeout=20) as r:
        return json.loads(r.read().decode())


def kernel_history(opener=urllib.request.urlopen, now=time.time, cache: Path | None = None) -> dict:
    """{releases: [...], fetched: seconds, stale: bool}. Uses the cache when it is fresh, or when the network fails."""
    cache = cache or _cache_path()
    saved = None
    try:
        saved = json.loads(cache.read_text())
    except (OSError, ValueError):
        pass
    if not (isinstance(saved, dict) and isinstance(saved.get("releases"), list) and records.number(saved.get("fetched"))):
        saved = None
    if saved and now() - saved["fetched"] < CACHE_HOURS * 3600:
        return {**saved, "stale": False}
    try:
        releases = _get(RELEASES, opener)
        commits = []
        for page in range(1, PAGES + 1):
            got = _get(f"{COMMITS}&page={page}", opener)
            commits += [{"title": ((c["commit"].get("message") or "").splitlines() or [""])[0],
                         "date": c["commit"]["committer"]["date"]} for c in got]
            if len(got) < 100:
                break
        data = {"releases": group(releases, commits), "fetched": int(now())}
    except (OSError, ValueError, KeyError):
        if saved:
            return {**saved, "stale": True}
        raise
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(data))
    except OSError:
        pass
    return {**data, "stale": False}


# ------------------------------------------------------------------ text for the window

def app_text() -> str:
    h = app_history()
    if not h:
        return "No change history was found."
    return "\n\n".join(f"{e['version']}\n{e['notes']}" for e in h)


def kernel_text(history: dict, running: str = "") -> str:
    lines = []
    if history.get("stale"):
        lines.append("(No connection: showing the list saved earlier.)\n")
    for r in history["releases"]:
        mark = "   <- running now" if running and r["version"] in running else ""
        lines.append(f"Kernel {r['version']}  ({r['date'][:10]}){mark}")
        lines.extend(f"  • {c}" for c in r["changes"]) if r["changes"] else lines.append("  • Packaging only; no patch changes.")
        lines.append("")
    return "\n".join(lines).strip() or "Nothing to show."
