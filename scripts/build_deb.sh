#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

VERSION="$(python3 -c 'import re, pathlib; s = pathlib.Path("'"$REPO_ROOT"'/src/babyblue/__init__.py").read_text(encoding="utf-8"); print(re.search(r"__version__\s*=\s*\"([^\"]+)\"", s).group(1))')"
PKG_NAME="babyblue"
ARCH="all"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

PKG_ROOT="$STAGE/${PKG_NAME}_${VERSION}_${ARCH}"
mkdir -p "$PKG_ROOT/DEBIAN"

# Python package
install -d -m 0755 "$PKG_ROOT/usr/lib/babyblue/babyblue"
install -m 0644 "$REPO_ROOT"/src/babyblue/*.py "$PKG_ROOT/usr/lib/babyblue/babyblue/"

# TUI launcher wrapper
install -d -m 0755 "$PKG_ROOT/usr/bin"
cat <<'EOF' > "$PKG_ROOT/usr/bin/babyblue-tui"
#!/bin/sh
exec env PYTHONPATH=/usr/lib/babyblue /usr/bin/python3 -m babyblue.cli "$@"
EOF
chmod 0755 "$PKG_ROOT/usr/bin/babyblue-tui"

# APPLaunch desktop entry and icon
install -d -m 0755 "$PKG_ROOT/usr/share/APPLaunch/applications"
install -m 0644 "$REPO_ROOT/system/babyblue.desktop" "$PKG_ROOT/usr/share/APPLaunch/applications/babyblue.desktop"

install -d -m 0755 "$PKG_ROOT/usr/share/APPLaunch/share/images"
install -m 0644 "$REPO_ROOT/assets/babyblue_100.png" "$PKG_ROOT/usr/share/APPLaunch/share/images/babyblue_100.png"

# Copyright / License
install -d -m 0755 "$PKG_ROOT/usr/share/doc/${PKG_NAME}"
install -m 0644 "$REPO_ROOT/LICENSE" "$PKG_ROOT/usr/share/doc/${PKG_NAME}/copyright"

# DEBIAN/control
cat <<EOF > "$PKG_ROOT/DEBIAN/control"
Package: ${PKG_NAME}
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: ${ARCH}
Maintainer: kanitawa <26862256+kanitawa@users.noreply.github.com>
Depends: python3, bluez
Description: Bluetooth pairing and management TUI helper for M5Stack CardputerZero
 Lightweight 45x10 terminal UI for M5CardputerZero-APPLaunch that manages
 BLE keyboards (including automatic LE Secure Connections fallback for
 SMP 0x0e kernel rejection), general Bluetooth devices, multi-controller
 selection, low-level error detection, and HCI driver reset recovery.
EOF

# DEBIAN/postinst
cat <<'EOF' > "$PKG_ROOT/DEBIAN/postinst"
#!/bin/sh
set -e

restart_user_applaunch() {
    for rdir in /run/user/*; do
        [ -d "$rdir" ] || continue
        uid="$(basename "$rdir")"
        case "$uid" in
            *[!0-9]*|"") continue ;;
        esac
        if [ "$uid" -lt 1000 ]; then
            continue
        fi
        uname="$(getent passwd "$uid" | cut -d: -f1 || true)"
        [ -n "$uname" ] || continue
        if [ -S "$rdir/bus" ]; then
            runuser -u "$uname" -- env XDG_RUNTIME_DIR="$rdir" DBUS_SESSION_BUS_ADDRESS="unix:path=$rdir/bus" \
                systemctl --user daemon-reload >/dev/null 2>&1 || true
            runuser -u "$uname" -- env XDG_RUNTIME_DIR="$rdir" DBUS_SESSION_BUS_ADDRESS="unix:path=$rdir/bus" \
                systemctl --user restart APPLaunch.service >/dev/null 2>&1 || true
        fi
    done
}

case "$1" in
    configure)
        restart_user_applaunch
        ;;
esac

exit 0
EOF
chmod 0755 "$PKG_ROOT/DEBIAN/postinst"

# DEBIAN/postrm
cat <<'EOF' > "$PKG_ROOT/DEBIAN/postrm"
#!/bin/sh
set -e

restart_user_applaunch() {
    for rdir in /run/user/*; do
        [ -d "$rdir" ] || continue
        uid="$(basename "$rdir")"
        case "$uid" in
            *[!0-9]*|"") continue ;;
        esac
        if [ "$uid" -lt 1000 ]; then
            continue
        fi
        uname="$(getent passwd "$uid" | cut -d: -f1 || true)"
        [ -n "$uname" ] || continue
        if [ -S "$rdir/bus" ]; then
            runuser -u "$uname" -- env XDG_RUNTIME_DIR="$rdir" DBUS_SESSION_BUS_ADDRESS="unix:path=$rdir/bus" \
                systemctl --user daemon-reload >/dev/null 2>&1 || true
            runuser -u "$uname" -- env XDG_RUNTIME_DIR="$rdir" DBUS_SESSION_BUS_ADDRESS="unix:path=$rdir/bus" \
                systemctl --user restart APPLaunch.service >/dev/null 2>&1 || true
        fi
    done
}

case "$1" in
    remove|purge)
        restart_user_applaunch
        ;;
esac

exit 0
EOF
chmod 0755 "$PKG_ROOT/DEBIAN/postrm"

mkdir -p "$REPO_ROOT/dist"
OUT_DEB="$REPO_ROOT/dist/${PKG_NAME}_${VERSION}_${ARCH}.deb"
dpkg-deb --root-owner-group --build "$PKG_ROOT" "$OUT_DEB"
echo "[babyblue] Built $OUT_DEB"
