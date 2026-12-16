#!/usr/bin/env bash
# Build a signed APT repository (with the listing Discover and GNOME Software read) from dist/*.deb.
#   SIGN_KEY=<gpg key id> ./packaging/build-repo.sh [output-dir]
# Without SIGN_KEY the repository is unsigned: fine for testing, never publish it.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="${1:-$here/dist/apt}"
shopt -s nullglob
debs=("$here"/dist/surface-companion_*_all.deb)
(( ${#debs[@]} )) || { echo "no .deb in dist/: run packaging/build-deb.sh first" >&2; exit 1; }
# only the newest version: apt installs that one anyway, and older ones stay on the releases page
debs=("$(printf '%s\n' "${debs[@]}" | sort -V | tail -1)")
rm -rf "$out"
mkdir -p "$out/pool" "$out/dists/stable/main/dep11"
cp "${debs[@]}" "$out/pool/"
cd "$out"

for arch in all amd64; do
  mkdir -p "dists/stable/main/binary-$arch"
  apt-ftparchive packages pool > "dists/stable/main/binary-$arch/Packages"
  gzip -9nk "dists/stable/main/binary-$arch/Packages"
done

# store listing
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
appstreamcli convert --format=yaml "$here/data/surface-companion.metainfo.xml" "$work/c.yml"
awk '/^Version:/ {print; print "Origin: surface-companion"; next}
     /^Type:/ {print; print "Package: surface-companion"; next}
     /^Icon:/ {print "Icon:\n  cached:\n  - name: surface-companion.png\n    width: 64\n    height: 64"; skip=1; next}
     skip && /^ / {next}
     {skip=0; print}' "$work/c.yml" > dists/stable/main/dep11/Components-amd64.yml
QT_QPA_PLATFORM=offscreen python3 - "$here/data/surface-companion.svg" "$work/surface-companion.png" <<'PY'
import sys
from PyQt6.QtCore import QSize
from PyQt6.QtGui import QGuiApplication, QImageReader
app = QGuiApplication([])
reader = QImageReader(sys.argv[1])
reader.setScaledSize(QSize(64, 64))
image = reader.read()
if image.isNull() or not image.save(sys.argv[2]):
    sys.exit("could not draw the icon (is Qt's SVG image plugin installed?): " + reader.errorString())
PY
tar -C "$work" -czf dists/stable/main/dep11/icons-64x64.tar.gz surface-companion.png
gzip -9nk dists/stable/main/dep11/Components-amd64.yml

apt-ftparchive -o APT::FTPArchive::Release::Origin=surface-companion -o APT::FTPArchive::Release::Label="Surface Companion" \
  -o APT::FTPArchive::Release::Suite=stable -o APT::FTPArchive::Release::Codename=stable \
  -o APT::FTPArchive::Release::Components=main -o APT::FTPArchive::Release::Architectures="all amd64" \
  release dists/stable > "$work/Release"
mv "$work/Release" dists/stable/Release

if [[ -n ${SIGN_KEY:-} ]]; then
  gpg --batch --yes --local-user "$SIGN_KEY" --clearsign -o dists/stable/InRelease dists/stable/Release
  gpg --batch --yes --local-user "$SIGN_KEY" -abs -o dists/stable/Release.gpg dists/stable/Release
  gpg --batch --yes --export "$SIGN_KEY" > surface-companion-archive.gpg
  echo "signed repository in $out"
else
  echo "UNSIGNED test repository in $out"
fi
