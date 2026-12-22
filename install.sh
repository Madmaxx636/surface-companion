#!/usr/bin/env bash
# Install or remove Surface Companion system-wide.
#   sudo ./install.sh              install (and pull in Python dependencies)
#   sudo ./install.sh --no-deps    install without touching the package manager
#   sudo ./install.sh --uninstall  remove everything this script installed
set -euo pipefail

LIB=/usr/lib/surface-companion
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mode=install; deps=1
for a in "$@"; do
  case "$a" in
    --uninstall) mode=uninstall ;;
    --no-deps) deps=0 ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

if [[ $EUID -ne 0 ]]; then
  echo "This needs administrator rights; re-running with sudo..." >&2
  exec sudo "$0" "$@"
fi

if [[ $mode == uninstall ]]; then
  systemctl disable --now surface-companion.service 2>/dev/null || true
  systemctl disable --now surface-companion-update.timer 2>/dev/null || true
  systemctl disable --now surface-companion-watch.service 2>/dev/null || true
  rm -f /usr/lib/systemd/system/surface-companion-watch.service /usr/bin/surface-companion-gpu
  rm -f /usr/lib/systemd/system/surface-companion-update.service /usr/lib/systemd/system/surface-companion-update.timer
  rm -f /etc/polkit-1/rules.d/49-surface-companion.rules
  rm -rf "$LIB"
  rm -rf /usr/share/plasma/plasmoids/org.surfacecompanion.widget
  rm -f /usr/bin/surface-companion /usr/bin/surface-companiond /usr/bin/surface-companion-ctl \
        /usr/bin/surface-companion-steam /usr/bin/surface-companion-game \
        /usr/share/polkit-1/actions/org.surfacecompanion.policy \
        /usr/share/dbus-1/system.d/org.surfacecompanion.Daemon.conf \
        /usr/share/dbus-1/system-services/org.surfacecompanion.Daemon.service \
        /usr/lib/systemd/system/surface-companion.service \
        /usr/lib/systemd/system/surface-companion-repair.service \
        /etc/apt/apt.conf.d/80surface-companion \
        /etc/pacman.d/hooks/surface-companion.hook \
        /etc/kernel/install.d/95-surface-companion.install \
        /usr/share/applications/surface-companion.desktop \
        /etc/xdg/autostart/surface-companion.desktop \
        /usr/share/icons/hicolor/scalable/apps/surface-companion.svg \
        /usr/share/icons/hicolor/symbolic/apps/surface-companion-symbolic.svg \
        /usr/share/plasma/systemsettings/externalmodules/kcm_surface_companion.desktop \
        /usr/share/metainfo/io.github.madmaxx636.surface_companion.metainfo.xml \
        /usr/share/bash-completion/completions/surface-companion /usr/share/bash-completion/completions/surface-companion-ctl
  rm -f /usr/local/share/man/man1/surface-companion*.1.gz /usr/local/share/man/man8/surface-companiond.8.gz
  systemctl daemon-reload || true
  echo "Removed. Settings and fix records remain in /var/lib/surface-companion (delete it if you want)."
  echo "Fixes you applied are left in place; undo them from the Fixes page before uninstalling if you want them gone."
  exit 0
fi

if [[ $deps -eq 1 ]]; then
  . /etc/os-release
  case " ${ID} ${ID_LIKE:-} " in
    *" debian "*|*" ubuntu "*) apt-get install -y python3 python3-gi python3-pyqt6 polkitd pkexec 2>/dev/null || apt-get install -y python3 python3-gi python3-pyqt6 policykit-1 ;;
    *" fedora "*|*" rhel "*)   dnf install -y python3 python3-gobject python3-pyqt6 polkit ;;
    *" arch "*)                pacman -S --needed --noconfirm python python-gobject python-pyqt6 polkit ;;
    *" suse "*)                zypper --non-interactive install python3 python3-gobject python3-qt6 polkit ;;
    *) echo "Unknown distribution: install Python 3, PyGObject, PyQt6 and polkit yourself, then use --no-deps." >&2 ;;
  esac
fi

install -d "$LIB"
rm -rf "$LIB/surface_companion"
cp -r "$here/src/surface_companion" "$LIB/"
find "$LIB" -name __pycache__ -type d -prune -exec rm -rf {} +

cat > /usr/bin/surface-companion <<'W'
#!/bin/sh
PYTHONPATH=/usr/lib/surface-companion exec python3 -m surface_companion "$@"
W
cat > /usr/bin/surface-companiond <<'W'
#!/bin/sh
PYTHONPATH=/usr/lib/surface-companion exec python3 -m surface_companion.daemon.service "$@"
W
cat > /usr/bin/surface-companion-ctl <<'W'
#!/bin/sh
PYTHONPATH=/usr/lib/surface-companion exec python3 -m surface_companion.ctl "$@"
W
cat > /usr/bin/surface-companion-steam <<'W'
#!/bin/sh
PYTHONPATH=/usr/lib/surface-companion exec python3 -m surface_companion.steamgs "$@"
W
cat > /usr/bin/surface-companion-game <<'W'
#!/bin/sh
PYTHONPATH=/usr/lib/surface-companion exec python3 -m surface_companion.steamgs --game "$@"
W
chmod 755 /usr/bin/surface-companion /usr/bin/surface-companiond /usr/bin/surface-companion-ctl \
          /usr/bin/surface-companion-steam /usr/bin/surface-companion-game
rm -rf /usr/share/plasma/plasmoids/org.surfacecompanion.widget
install -d /usr/share/plasma/plasmoids
cp -r "$here/data/plasmoid/org.surfacecompanion.widget" /usr/share/plasma/plasmoids/
chmod -R a+rX /usr/share/plasma/plasmoids/org.surfacecompanion.widget

install -Dm644 "$here/data/org.surfacecompanion.policy" /usr/share/polkit-1/actions/org.surfacecompanion.policy
install -Dm644 "$here/data/org.surfacecompanion.Daemon.conf" /usr/share/dbus-1/system.d/org.surfacecompanion.Daemon.conf
install -Dm644 "$here/data/org.surfacecompanion.Daemon.service" /usr/share/dbus-1/system-services/org.surfacecompanion.Daemon.service
install -Dm644 "$here/data/surface-companion.service" /usr/lib/systemd/system/surface-companion.service
install -Dm755 "$here/data/surface-companion-gpu" /usr/bin/surface-companion-gpu
install -Dm644 "$here/data/surface-companion-repair.service" /usr/lib/systemd/system/surface-companion-repair.service
install -Dm644 "$here/data/surface-companion-watch.service" /usr/lib/systemd/system/surface-companion-watch.service
install -Dm644 "$here/data/surface-companion-update.service" /usr/lib/systemd/system/surface-companion-update.service
install -Dm644 "$here/data/surface-companion-update.timer" /usr/lib/systemd/system/surface-companion-update.timer
# Repair after updates: each package manager starts surface-companion-repair.service when it is done.
command -v apt-get >/dev/null && install -Dm644 "$here/data/hooks/apt-80surface-companion" /etc/apt/apt.conf.d/80surface-companion
command -v pacman >/dev/null && install -Dm644 "$here/data/hooks/pacman-surface-companion.hook" /etc/pacman.d/hooks/surface-companion.hook
command -v kernel-install >/dev/null && install -Dm755 "$here/data/hooks/kernel-install-95-surface-companion.install" /etc/kernel/install.d/95-surface-companion.install
install -Dm644 "$here/data/surface-companion.desktop" /usr/share/applications/surface-companion.desktop
install -Dm644 "$here/data/surface-companion-autostart.desktop" /etc/xdg/autostart/surface-companion.desktop
install -Dm644 "$here/data/surface-companion.svg" /usr/share/icons/hicolor/scalable/apps/surface-companion.svg
install -Dm644 "$here/data/surface-companion-systemsettings.desktop" /usr/share/plasma/systemsettings/externalmodules/kcm_surface_companion.desktop
install -Dm644 "$here/data/surface-companion-symbolic.svg" /usr/share/icons/hicolor/symbolic/apps/surface-companion-symbolic.svg
install -Dm644 "$here/data/surface-companion.metainfo.xml" /usr/share/metainfo/io.github.madmaxx636.surface_companion.metainfo.xml
for page in "$here"/data/man/*; do
  sec="${page##*.}"; install -d "/usr/local/share/man/man$sec"
  gzip -9nc "$page" > "/usr/local/share/man/man$sec/$(basename "$page").gz"
done
ln -sf surface-companion-steam.1.gz /usr/local/share/man/man1/surface-companion-game.1.gz
for c in "$here"/data/completions/*; do install -Dm644 "$c" "/usr/share/bash-completion/completions/$(basename "$c")"; done
gtk-update-icon-cache -q /usr/share/icons/hicolor 2>/dev/null || true
update-desktop-database -q /usr/share/applications 2>/dev/null || true

systemctl daemon-reload
systemctl reload dbus 2>/dev/null || systemctl reload dbus-broker 2>/dev/null || true
systemctl enable --now surface-companion.service
systemctl enable --now surface-companion-update.timer
systemctl enable --now surface-companion-watch.service
echo "Installed. Open “Surface Companion” from your application menu, or run: surface-companion"
