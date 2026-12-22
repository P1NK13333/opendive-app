#!/usr/bin/env bash
# Turns dist/OpenDive (PyInstaller onedir) into dist/opendive_<version>_<arch>.deb for Ubuntu.
# Install with:  sudo apt install ./opendive_<version>_amd64.deb
set -euo pipefail
cd "$(dirname "$0")/../.."
VERSION=$(python3 -c "import re;print(re.search(r'__version__ = \"(.+)\"', open('opendive/__init__.py').read()).group(1))")
ARCH=$(dpkg --print-architecture)
SRC=dist/OpenDive
[ -x "$SRC/OpenDive" ] || { echo "run pyinstaller first ($SRC/OpenDive missing)"; exit 1; }

ROOT=$(mktemp -d)
trap 'rm -rf "$ROOT"' EXIT
chmod 755 "$ROOT"
install -d "$ROOT/DEBIAN" "$ROOT/opt" "$ROOT/usr/bin" "$ROOT/usr/share/applications" \
           "$ROOT/usr/share/icons/hicolor/256x256/apps" "$ROOT/usr/share/icons/hicolor/512x512/apps"
cp -a "$SRC" "$ROOT/opt/opendive"
ln -s /opt/opendive/OpenDive "$ROOT/usr/bin/opendive"
python3 - "$ROOT" <<'PY'
import sys
from PIL import Image
root = sys.argv[1]
im = Image.open("packaging/assets/icon-1024.png").convert("RGBA")
for n in (256, 512):
    im.resize((n, n), Image.LANCZOS).save(f"{root}/usr/share/icons/hicolor/{n}x{n}/apps/opendive.png")
PY
cat > "$ROOT/usr/share/applications/opendive.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=OpenDive
Comment=Talk or type, and it uses your computer for you
Exec=/opt/opendive/OpenDive
Icon=opendive
Terminal=false
Categories=Utility;Accessibility;
StartupWMClass=OpenDive
DESK
SIZE=$(du -sk "$ROOT/opt" | cut -f1)
cat > "$ROOT/DEBIAN/control" <<CTL
Package: opendive
Version: $VERSION
Architecture: $ARCH
Maintainer: OpenDive <noreply@opendive.invalid>
Installed-Size: $SIZE
Depends: libportaudio2, libxcb-cursor0, libxkbcommon-x11-0, libegl1, libfontconfig1, libdbus-1-3, libxcb-xinerama0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-randr0, libxcb-render-util0, libxcb-shape0, libxtst6, xdg-desktop-portal, gstreamer1.0-tools, gstreamer1.0-pipewire, gstreamer1.0-plugins-base, gstreamer1.0-plugins-good
Recommends: xclip, espeak-ng, xdg-desktop-portal-gnome | xdg-desktop-portal-kde
Section: utils
Priority: optional
Description: Voice and typing assistant that sees your screen and clicks for you
 OpenDive listens for what you ask, looks at the screen and uses the mouse and
 keyboard to do it, with Claude or a local model (LM Studio / Ollama).
 Works in Xorg and Wayland sessions; on Wayland it asks once, through the
 desktop's remote-desktop permission, to see the screen and use the mouse.
CTL
cat > "$ROOT/DEBIAN/postinst" <<'POST'
#!/bin/sh
set -e
command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/share/applications || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
exit 0
POST
chmod 755 "$ROOT/DEBIAN/postinst"
OUT="dist/opendive_${VERSION}_${ARCH}.deb"
dpkg-deb --root-owner-group --build -Zxz "$ROOT" "$OUT"
echo "built $OUT"
