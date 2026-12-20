import hashlib
import io

import pytest

from surface_companion.pkg import isofetch as iso

LISTING = '<a href="24.04.5/">x</a><a href="26.04/">x</a><a href="26.04.1/">x</a><a href="26.10/">x</a><a href="27.04/">x</a><a href="resolute/">x</a>'
DATA = b"installer image bytes" * 1000
DIGEST = hashlib.sha256(DATA).hexdigest()


class Resp(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def server(sums_for=("26.04", "26.04.1", "26.10"), image=DATA, digest=DIGEST):
    def opener(url, timeout=0):
        if url == iso.BASE:
            return Resp(LISTING.encode())
        for v in sums_for:
            if url == f"{iso.BASE}{v}/release/SHA256SUMS":
                return Resp(f"{digest} *kubuntu-{v}-desktop-amd64.iso\n".encode())
            if url == f"{iso.BASE}{v}/release/kubuntu-{v}-desktop-amd64.iso":
                return Resp(image)
        if url.endswith("SHA256SUMS.gpg"):
            return Resp(b"sig")
        raise OSError("404")
    return opener


def test_versions_are_read_newest_first_and_codename_folders_ignored():
    assert iso.versions(LISTING) == ["27.04", "26.10", "26.04.1", "26.04", "24.04.5"]


def test_the_newest_release_with_a_real_image_wins():
    found = iso.releases(server())
    assert [r.version for r in found] == ["26.10", "26.04.1", "26.04"]       # 27.04 has no image yet
    assert iso.pick(found).version == "26.10" and not iso.pick(found).lts
    assert iso.pick(found, lts_only=True).version == "26.04.1" and iso.pick(found, True).lts
    assert iso.pick(found, True).label == "Kubuntu 26.04.1 (long-term support)"


def test_nothing_found_is_an_error():
    with pytest.raises(iso.FetchError):
        iso.releases(server(sums_for=()))


def test_a_good_download_is_kept_and_reused(tmp_path, monkeypatch):
    monkeypatch.setattr(iso, "check_signature", lambda s, g: "verified")
    rel = iso.releases(server())[0]
    seen, lines = [], []
    path = iso.download(rel, str(tmp_path), lines.append, lambda a, b: seen.append((a, b)), server())
    assert open(path, "rb").read() == DATA and seen[-1] == (len(DATA), len(DATA)) and not list(tmp_path.glob("*.part"))
    lines.clear()
    iso.download(rel, str(tmp_path), lines.append, None, lambda *a, **k: (_ for _ in ()).throw(AssertionError("no download")))
    assert "already here" in lines[0]


def test_a_corrupt_download_is_thrown_away(tmp_path, monkeypatch):
    monkeypatch.setattr(iso, "check_signature", lambda s, g: "verified")
    rel = iso.releases(server())[0]
    with pytest.raises(iso.FetchError, match="doesn't match"):
        iso.download(rel, str(tmp_path), lambda m: None, None, server(image=b"tampered"))
    assert list(tmp_path.iterdir()) == []


def test_a_bad_signature_discards_the_image(tmp_path, monkeypatch):
    def bad(s, g):
        raise iso.FetchError("The checksum list's signature is wrong; not downloading.")
    monkeypatch.setattr(iso, "check_signature", bad)
    rel = iso.releases(server())[0]
    with pytest.raises(iso.FetchError, match="signature"):
        iso.download(rel, str(tmp_path), lambda m: None, None, server())
    assert list(tmp_path.iterdir()) == []


def test_signature_check_results(monkeypatch):
    from types import SimpleNamespace as R
    monkeypatch.setattr(iso.shutil, "which", lambda n: "/usr/bin/gpgv")
    monkeypatch.setattr(iso.os.path, "exists", lambda p: True)
    assert iso.check_signature(b"a", b"b", run=lambda *a, **k: R(returncode=0, stderr=b"")) == "verified"
    assert iso.check_signature(b"a", b"b", run=lambda *a, **k: R(returncode=2, stderr=b"[GNUPG:] NO_PUBKEY 1")) == "unchecked"
    with pytest.raises(iso.FetchError):
        iso.check_signature(b"a", b"b", run=lambda *a, **k: R(returncode=1, stderr=b"BAD signature"))
    monkeypatch.setattr(iso.shutil, "which", lambda n: None)
    assert iso.check_signature(b"a", b"b") == "unchecked"
