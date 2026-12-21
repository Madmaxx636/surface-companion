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
# Two suites. "stable" offers the newest milestone release (a version with no "~beta" in it). "beta" offers the newest
# build of all, so someone on the beta channel also gets a stable release that is newer than the last beta.
# Only those two files are published: apt installs the newest anyway, and older ones stay on the releases page.
mapfile -t sorted < <(printf '%s\n' "${debs[@]}" | sort -V)
beta_deb="${sorted[-1]}"
stable_deb=""
for d in "${sorted[@]}"; do [[ $d == *"~beta"* ]] || stable_deb="$d"; done
[[ -n $stable_deb ]] || { echo "no stable (non-beta) .deb in dist/: a repository needs one" >&2; exit 1; }
rm -rf "$out"
mkdir -p "$out/pool"
cp "$stable_deb" "$beta_deb" "$out/pool/"
cd "$out"
declare -A suite_deb=([stable]="$(basename "$stable_deb")" [beta]="$(basename "$beta_deb")")

work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
for suite in stable beta; do
mkdir -p "dists/$suite/main/dep11"
for arch in all amd64; do
  mkdir -p "dists/$suite/main/binary-$arch"
  apt-ftparchive packages "pool/${suite_deb[$suite]}" > "dists/$suite/main/binary-$arch/Packages"
  gzip -9nk "dists/$suite/main/binary-$arch/Packages"
done

# store listing
appstreamcli convert --format=yaml "$here/data/surface-companion.metainfo.xml" "$work/c.yml"
awk '/^Version:/ {print; print "Origin: surface-companion"; next}
     /^Type:/ {print; print "Package: surface-companion"; next}
     /^Icon:/ {print "Icon:\n  cached:\n  - name: surface-companion.png\n    width: 64\n    height: 64"; skip=1; next}
     skip && /^ / {next}
     {skip=0; print}' "$work/c.yml" > dists/$suite/main/dep11/Components-amd64.yml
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
tar -C "$work" -czf dists/$suite/main/dep11/icons-64x64.tar.gz surface-companion.png
gzip -9nk dists/$suite/main/dep11/Components-amd64.yml

apt-ftparchive -o APT::FTPArchive::Release::Origin=surface-companion -o APT::FTPArchive::Release::Label="Surface Companion" \
  -o APT::FTPArchive::Release::Suite=$suite -o APT::FTPArchive::Release::Codename=$suite \
  -o APT::FTPArchive::Release::Components=main -o APT::FTPArchive::Release::Architectures="all amd64" \
  release dists/$suite > "$work/Release"
mv "$work/Release" dists/$suite/Release

done

if [[ -n ${SIGN_KEY:-} ]]; then
  for suite in stable beta; do
    gpg --batch --yes --local-user "$SIGN_KEY" --clearsign -o dists/$suite/InRelease dists/$suite/Release
    gpg --batch --yes --local-user "$SIGN_KEY" -abs -o dists/$suite/Release.gpg dists/$suite/Release
  done
  gpg --batch --yes --export "$SIGN_KEY" > surface-companion-archive.gpg
  echo "signed repository in $out"
else
  echo "UNSIGNED test repository in $out"
fi
