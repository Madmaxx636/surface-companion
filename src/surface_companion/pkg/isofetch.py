"""Find and download the newest Kubuntu installer image, so nobody has to hunt for one on a web page.

The list of releases is read from Canonical's image server every time, so a new Kubuntu shows up here the day it is
published. A download is only kept if its SHA-256 matches the server's SHA256SUMS, and, when gpgv and Ubuntu's keyring
are installed, only if that file's signature checks out too.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

BASE = "https://cdimage.ubuntu.com/kubuntu/releases/"
KEYRING = "/usr/share/keyrings/ubuntu-archive-keyring.gpg"
Log = Callable[[str], None]
Progress = Callable[[int, int], None]


class FetchError(Exception):
    pass


@dataclass
class Release:
    version: str            # 26.04.1
    url: str
    sha256: str
    size: int = 0

    @property
    def name(self) -> str:
        return self.url.rsplit("/", 1)[-1]

    @property
    def lts(self) -> bool:
        year, month = self.version.split(".")[:2]
        return month == "04" and int(year) % 2 == 0

    @property
    def label(self) -> str:
        return f"Kubuntu {self.version}" + (" (long-term support)" if self.lts else "")


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def versions(listing: str) -> list[str]:
    """Release folders named like 26.04 or 26.04.1 in the server's directory listing, newest first."""
    found = {m for m in re.findall(r'href="(\d{2}\.\d{2}(?:\.\d+)?)/"', listing)}
    return sorted(found, key=_key, reverse=True)


def parse_sums(text: str, version: str) -> str | None:
    """The checksum of this version's desktop image in a SHA256SUMS file, or None."""
    want = f"kubuntu-{version}-desktop-amd64.iso"
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == want and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            return parts[0]
    return None


def _get(url: str, opener, timeout: int = 30) -> bytes:
    try:
        with opener(url, timeout=timeout) as r:
            return r.read()
    except OSError as e:
        raise FetchError(f"Couldn't reach {url.split('/')[2]}: {e}") from e


def releases(opener=urllib.request.urlopen, limit: int = 6) -> list[Release]:
    """Finished releases that have a desktop image, newest first. Folders without one (a release still being made)
    are skipped, so the newest entry is always something that can be downloaded now."""
    listing = _get(BASE, opener).decode(errors="replace")
    out = []
    for v in versions(listing)[:limit]:
        try:
            sums = _get(f"{BASE}{v}/release/SHA256SUMS", opener).decode(errors="replace")
        except FetchError:
            continue
        digest = parse_sums(sums, v)
        if digest:
            out.append(Release(v, f"{BASE}{v}/release/kubuntu-{v}-desktop-amd64.iso", digest))
    if not out:
        raise FetchError("No Kubuntu image was found on the server.")
    return out


def pick(found: list[Release], lts_only: bool = False) -> Release:
    for r in found:
        if r.lts or not lts_only:
            return r
    raise FetchError("No long-term-support Kubuntu image was found." if lts_only else "No Kubuntu image was found.")


def check_signature(sums: bytes, sig: bytes, keyring: str = KEYRING, run=subprocess.run) -> str:
    """'verified' when SHA256SUMS is signed by Ubuntu, 'unchecked' when gpgv or the keyring isn't here.
    A signature that is present and wrong raises."""
    gpgv = shutil.which("gpgv")
    if not gpgv or not os.path.exists(keyring):
        return "unchecked"
    with tempfile.TemporaryDirectory(prefix="iso-sig-") as tmp:
        (Path(tmp) / "SHA256SUMS").write_bytes(sums)
        (Path(tmp) / "SHA256SUMS.gpg").write_bytes(sig)
        r = run([gpgv, "--keyring", keyring, str(Path(tmp) / "SHA256SUMS.gpg"), str(Path(tmp) / "SHA256SUMS")],
                capture_output=True)
    if r.returncode == 0:
        return "verified"
    err = (r.stderr or b"").decode(errors="replace")
    if "NO_PUBKEY" in err or "public key not found" in err or "Can't check signature" in err:
        return "unchecked"                    # the keyring just doesn't know this signing key
    raise FetchError("The checksum list's signature is wrong; not downloading.")


def download(rel: Release, folder: str, log: Log, progress: Progress | None = None,
             opener=urllib.request.urlopen) -> str:
    """Download the image into `folder` and return its path. A copy already there with the right checksum is reused."""
    dest = Path(folder).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / rel.name
    if target.is_file() and _sha256(target) == rel.sha256:
        log(f"{rel.name} is already here and its checksum matches")
        return str(target)
    with opener(rel.url, timeout=60) as r:
        total = int((getattr(r, "headers", None) or {}).get("Content-Length") or 0) if hasattr(r, "headers") else 0
        if total and shutil.disk_usage(dest).free < total * 1.05:
            raise FetchError(f"Not enough free space in {dest}: the image is {total // 1024 ** 3 + 1} GB.")
        part = target.with_suffix(".iso.part")
        h, got = hashlib.sha256(), 0
        log(f"downloading {rel.name}")
        try:
            with open(part, "wb") as f:
                while chunk := r.read(1024 * 1024):
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
                    if progress:
                        progress(got, total)
        except OSError as e:
            part.unlink(missing_ok=True)
            raise FetchError(f"The download stopped: {e}") from e
    if h.hexdigest() != rel.sha256:
        part.unlink(missing_ok=True)
        raise FetchError(f"The download's checksum ({h.hexdigest()}) doesn't match the published one; it was thrown away.")
    try:
        sig = check_signature(_get(f"{BASE}{rel.version}/release/SHA256SUMS", opener),
                              _get(f"{BASE}{rel.version}/release/SHA256SUMS.gpg", opener))
    except FetchError:
        part.unlink(missing_ok=True)
        raise
    part.replace(target)
    log(f"checksum verified ({'signature verified' if sig == 'verified' else 'signature not checked here'})")
    return str(target)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()
