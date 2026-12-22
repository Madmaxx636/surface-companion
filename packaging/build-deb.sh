#!/usr/bin/env bash
# Build dist/surface-companion_<version>_all.deb (pure Python, so architecture "all").
# Needs only dpkg-deb. Run from anywhere: ./packaging/build-deb.sh
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$here"
version="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/surface_companion/__init__.py)"
[[ -n $version ]] || { echo "could not read version" >&2; exit 1; }
pkg=surface-companion
maint="$(git config user.name) <$(git config user.email)>"
out="dist/${pkg}_${version}_all.deb"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
root="$stage/root"

d() { install -d -m 755 "$root/$1"; }
f() { install -D -m "${3:-644}" "$here/$1" "$root/$2"; }

d usr/lib/surface-companion
cp -r src/surface_companion "$root/usr/lib/surface-companion/"
find "$root" -name __pycache__ -type d -prune -exec rm -rf {} +
find "$root/usr/lib/surface-companion" -type f -exec chmod 644 {} +

install -D -m 755 /dev/stdin "$root/usr/bin/surface-companion" <<'W'
#!/bin/sh
PYTHONPATH=/usr/lib/surface-companion exec python3 -m surface_companion "$@"
W
install -D -m 755 /dev/stdin "$root/usr/bin/surface-companiond" <<'W'
#!/bin/sh
PYTHONPATH=/usr/lib/surface-companion exec python3 -m surface_companion.daemon.service "$@"
W

install -D -m 755 /dev/stdin "$root/usr/bin/surface-companion-ctl" <<'W'
#!/bin/sh
PYTHONPATH=/usr/lib/surface-companion exec python3 -m surface_companion.ctl "$@"
W
install -D -m 755 /dev/stdin "$root/usr/bin/surface-companion-steam" <<'W'
#!/bin/sh
PYTHONPATH=/usr/lib/surface-companion exec python3 -m surface_companion.steamgs "$@"
W
install -D -m 755 /dev/stdin "$root/usr/bin/surface-companion-game" <<'W'
#!/bin/sh
PYTHONPATH=/usr/lib/surface-companion exec python3 -m surface_companion.steamgs --game "$@"
W
d usr/share/plasma/plasmoids
cp -r data/plasmoid/org.surfacecompanion.widget "$root/usr/share/plasma/plasmoids/"
find "$root/usr/share/plasma/plasmoids" -type f -exec chmod 644 {} +

f data/surface-companion-update.service usr/lib/systemd/system/surface-companion-update.service
f data/surface-companion-update.timer usr/lib/systemd/system/surface-companion-update.timer
f data/org.surfacecompanion.policy usr/share/polkit-1/actions/org.surfacecompanion.policy
f data/org.surfacecompanion.Daemon.conf usr/share/dbus-1/system.d/org.surfacecompanion.Daemon.conf
f data/org.surfacecompanion.Daemon.service usr/share/dbus-1/system-services/org.surfacecompanion.Daemon.service
f data/surface-companion.service usr/lib/systemd/system/surface-companion.service
f data/surface-companion-repair.service usr/lib/systemd/system/surface-companion-repair.service
install -D -m 755 data/surface-companion-gpu "$root/usr/bin/surface-companion-gpu"
f data/surface-companion-watch.service usr/lib/systemd/system/surface-companion-watch.service
f data/hooks/apt-80surface-companion etc/apt/apt.conf.d/80surface-companion
f data/surface-companion.desktop usr/share/applications/surface-companion.desktop
f data/surface-companion-autostart.desktop etc/xdg/autostart/surface-companion.desktop
f data/surface-companion.svg usr/share/icons/hicolor/scalable/apps/surface-companion.svg
f data/surface-companion-systemsettings.desktop usr/share/plasma/systemsettings/externalmodules/kcm_surface_companion.desktop
f data/surface-companion-symbolic.svg usr/share/icons/hicolor/symbolic/apps/surface-companion-symbolic.svg
# manual pages and shell completion
for page in data/man/*; do
  sec="${page##*.}"; d "usr/share/man/man$sec"
  gzip -9nc "$page" > "$root/usr/share/man/man$sec/$(basename "$page").gz"
  chmod 644 "$root/usr/share/man/man$sec/$(basename "$page").gz"
done
ln -s surface-companion-steam.1.gz "$root/usr/share/man/man1/surface-companion-game.1.gz"
for c in data/completions/*; do f "$c" "usr/share/bash-completion/completions/$(basename "$c")"; done
# software-centre metadata, with the release list taken from CHANGELOG.md and the dates of the tags
d usr/share/metainfo
python3 - "$version" > "$root/usr/share/metainfo/io.github.madmaxx636.surface_companion.metainfo.xml" <<'PY'
import re, subprocess, sys, time
current, releases = sys.argv[1], []
for v in re.findall(r"^## (\S+)", open("CHANGELOG.md").read(), re.M):
    date = subprocess.run(["git", "log", "-1", "--format=%cs", "v" + v.replace("~", "-")], capture_output=True,
                          text=True).stdout.strip()
    if date:
        releases.append((v, date))
if current not in [v for v, _ in releases]:
    releases.insert(0, (current, time.strftime("%Y-%m-%d")))
lines = "".join(f'    <release version="{v}" date="{date}"' + (' type="development"' if "~" in v else "") + "/>\n"
                for v, date in releases)
text = open("data/surface-companion.metainfo.xml").read()
print(text.replace("  <content_rating", f"  <releases>\n{lines}  </releases>\n  <content_rating"), end="")
PY
chmod 644 "$root/usr/share/metainfo/io.github.madmaxx636.surface_companion.metainfo.xml"
# The update repository, once its public key exists: installing this package then keeps it updated from the app store.
if [[ -f data/surface-companion-archive.gpg ]]; then
  f data/surface-companion-archive.gpg usr/share/keyrings/surface-companion-archive.gpg
  f data/surface-companion.sources etc/apt/sources.list.d/surface-companion.sources
fi
f README.md usr/share/doc/$pkg/README.md
f CHANGELOG.md usr/share/doc/$pkg/CHANGELOG.md

# Debian changelog, taken from CHANGELOG.md's newest section
install -d -m 755 "$root/usr/share/doc/$pkg"
{
  echo "$pkg ($version) unstable; urgency=low"
  echo
  awk '/^## /{n++; next} n==1 && NF {print}' CHANGELOG.md | sed 's/^- /* /' | fold -s -w 74 | sed 's/^/  /; s/ *$//'
  echo
  echo " -- $maint  $(date -R)"
} | gzip -9n > "$root/usr/share/doc/$pkg/changelog.gz"
chmod 644 "$root/usr/share/doc/$pkg/changelog.gz"

cat > "$root/usr/share/doc/$pkg/copyright" <<C
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: Surface Companion

Files: *
Copyright: 2026 Surface Companion contributors
License: Expat
 Permission is hereby granted, free of charge, to any person obtaining a copy
 of this software and associated documentation files (the "Software"), to deal
 in the Software without restriction, including without limitation the rights
 to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 copies of the Software, and to permit persons to whom the Software is
 furnished to do so, subject to the following conditions:
 .
 The above copyright notice and this permission notice shall be included in all
 copies or substantial portions of the Software.
 .
 THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 SOFTWARE.
C
chmod 644 "$root/usr/share/doc/$pkg/copyright"

find "$root" -type d -exec chmod 755 {} +      # install -D leaves parents group-writable under some umasks
find "$root/usr/lib/surface-companion" -type f -exec chmod 644 {} +

# ---- control files
ctl="$root/DEBIAN"
install -d -m 755 "$ctl"
size="$(du -sk --exclude=DEBIAN "$root" | cut -f1)"
cat > "$ctl/control" <<C
Package: $pkg
Version: $version
Section: utils
Priority: optional
Architecture: all
Homepage: https://github.com/Madmaxx636/surface-companion
Maintainer: $maint
Installed-Size: $size
Depends: python3 (>= 3.10), python3-gi, gir1.2-glib-2.0, python3-pyqt6, dbus, polkitd | policykit-1, pkexec | policykit-1, systemd, init-system-helpers (>= 1.54~)
Recommends: thermald
Suggests: iptsd, libcamera-tools, xorriso, squashfs-tools
Description: Control and fix Microsoft Surface hardware on Linux
 One window for brightness, keyboard backlight, performance profile, sleep
 and wake, battery, temperatures and fans, touch and pen, cameras and the
 Surface Book detach latch. Also lists the linux-surface project's documented
 workarounds for your model, and installs and updates the linux-surface
 kernel and drivers.
 .
 A small root service applies changes and asks polkit before each one. The
 window looks the same on every desktop environment.
C
printf '%s\n' /etc/xdg/autostart/surface-companion.desktop /etc/apt/apt.conf.d/80surface-companion > "$ctl/conffiles"
if [[ -f $root/etc/apt/sources.list.d/surface-companion.sources ]]; then
  echo /etc/apt/sources.list.d/surface-companion.sources >> "$ctl/conffiles"
fi

# The services are handled the way Debian packages do it (deb-systemd-helper): switched on when first installed,
# and left alone afterwards, so one you turned off stays off through updates.
cat > "$ctl/postinst" <<'S'
#!/bin/sh
set -e
UNITS="surface-companion.service surface-companion-update.timer surface-companion-watch.service"
if [ "$1" = configure ]; then
    python3 -m compileall -q /usr/lib/surface-companion >/dev/null 2>&1 || true
    if [ -z "$2" ] && [ ! -e /var/lib/surface-companion/autofix.json ]; then      # first install, not an upgrade
        mkdir -p /var/lib/surface-companion
        echo '{"await_setup": true}' > /var/lib/surface-companion/autofix.json
    fi
    gtk-update-icon-cache -q /usr/share/icons/hicolor 2>/dev/null || true
    update-desktop-database -q /usr/share/applications 2>/dev/null || true
fi
if [ "$1" = configure ] || [ "$1" = abort-upgrade ] || [ "$1" = abort-remove ]; then
    for unit in $UNITS; do
        deb-systemd-helper unmask "$unit" >/dev/null || true
        if deb-systemd-helper --quiet was-enabled "$unit"; then
            deb-systemd-helper enable "$unit" >/dev/null || true
        else
            deb-systemd-helper update-state "$unit" >/dev/null || true
        fi
    done
    if [ -d /run/systemd/system ]; then
        systemctl --system daemon-reload >/dev/null || true
        # the new service's bus policy, before it starts (works with dbus-daemon and dbus-broker)
        dbus-send --system --type=method_call --dest=org.freedesktop.DBus / org.freedesktop.DBus.ReloadConfig >/dev/null 2>&1 || true
        # restart starts them too; one that is switched off is left stopped
        for unit in $UNITS; do
            if deb-systemd-helper --quiet is-enabled "$unit"; then
                # the timer is only started: restarting one whose boot delay has passed runs an update check at once,
                # in the middle of this install
                case "$unit" in *.timer) action=start ;; *) action=restart ;; esac
                if [ "$unit" = surface-companion.service ] && grep -qs "/$unit" /proc/self/cgroup; then
                    # an older version's own "Update" is installing this: restarting the service now would kill the
                    # package manager half way, so it is restarted once the package manager has finished
                    systemd-run --collect --quiet env PYTHONPATH=/usr/lib/surface-companion python3 -c \
                        'import os; from surface_companion.fixes import auto; auto.wait_for_package_manager(); os.execvp("systemctl", ["systemctl", "restart", "surface-companion.service"])' \
                        >/dev/null || true
                    continue
                fi
                deb-systemd-invoke "$action" "$unit" >/dev/null || true
            fi
        done
    fi
fi
exit 0
S
cat > "$ctl/prerm" <<'S'
#!/bin/sh
set -e
if [ "$1" = remove ] && [ -d /run/systemd/system ]; then
    deb-systemd-invoke stop surface-companion.service surface-companion-update.timer surface-companion-watch.service >/dev/null || true
fi
exit 0
S
cat > "$ctl/postrm" <<'S'
#!/bin/sh
set -e
UNITS="surface-companion.service surface-companion-update.timer surface-companion-watch.service"
case "$1" in
    remove|purge)
        rm -rf /usr/lib/surface-companion          # byte-code written by postinst
        rm -f /etc/polkit-1/rules.d/49-surface-companion.rules
        [ -d /run/systemd/system ] && systemctl --system daemon-reload >/dev/null 2>&1 || true
        ;;
esac
# removed: masked, which keeps what was switched on so that installing again brings it back; purged: forgotten
if command -v deb-systemd-helper >/dev/null; then
    for unit in $UNITS; do
        case "$1" in
            remove) deb-systemd-helper mask "$unit" >/dev/null || true ;;
            purge)  deb-systemd-helper purge "$unit" >/dev/null || true
                    deb-systemd-helper unmask "$unit" >/dev/null || true ;;
        esac
    done
fi
if [ "$1" = purge ]; then
    rm -rf /var/lib/surface-companion
fi
exit 0
S
chmod 755 "$ctl/postinst" "$ctl/prerm" "$ctl/postrm"

( cd "$root" && find . -path ./DEBIAN -prune -o -type f -print | sed 's|^\./||' | sort | xargs md5sum > DEBIAN/md5sums )
chmod 644 "$ctl/md5sums"

mkdir -p dist
dpkg-deb --root-owner-group -Zxz --build "$root" "$out" >/dev/null
( cd dist && sha256sum "$(basename "$out")" > "$(basename "$out").sha256" )
echo "Built $out"
cat "$out.sha256"
