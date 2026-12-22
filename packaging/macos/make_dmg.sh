#!/bin/bash
# Turns dist/OpenDive.app into dist/OpenDive-<version>-macOS-<arch>.dmg (drag to Applications).
#
# Signing:
#   * default: ad-hoc signature (free). On first launch: open once, then System Settings -> Privacy & Security -> Open Anyway.
#   * optional: set CODESIGN_IDENTITY="Developer ID Application: Name (TEAMID)" to sign properly, and
#     NOTARY_PROFILE=<keychain profile from `xcrun notarytool store-credentials`> to notarize.
set -euo pipefail
cd "$(dirname "$0")/../.."
APP="dist/OpenDive.app"
VERSION=$(python3 -c "import re;print(re.search(r'__version__\s*=\s*\"([^\"]+)\"',open('opendive/__init__.py').read()).group(1))")
ARCH=$(uname -m)
DMG="dist/OpenDive-${VERSION}-macOS-${ARCH}.dmg"
ENT="packaging/macos/entitlements.plist"
IDENTITY="${CODESIGN_IDENTITY:--}"

[ -d "$APP" ] || { echo "Build the app first: pyinstaller --noconfirm opendive.spec"; exit 1; }

echo "Signing ($IDENTITY)..."
OPTS=(--force --timestamp=none --sign "$IDENTITY")
if [ "$IDENTITY" != "-" ]; then OPTS=(--force --timestamp --options runtime --entitlements "$ENT" --sign "$IDENTITY"); fi
# sign inside-out: every library first, then the app
find "$APP/Contents" -type f \( -name "*.dylib" -o -name "*.so" -o -perm -u+x \) -print0 |
  while IFS= read -r -d '' f; do
    if file "$f" | grep -q "Mach-O"; then codesign "${OPTS[@]}" "$f" 2>/dev/null || true; fi
  done
codesign "${OPTS[@]}" "$APP"
codesign --verify --deep --strict "$APP" && echo "Signature OK"

echo "Building DMG..."
STAGE=$(mktemp -d)
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
cat > "$STAGE/First launch - read me.txt" <<TXT
1. Drag OpenDive onto the Applications folder.
2. Double-click OpenDive in Applications and close the warning. Then open System Settings >
   Privacy & Security, scroll down and click "Open Anyway" next to OpenDive. Only needed the
   first time, because this copy isn't notarized by Apple.
3. OpenDive lives in the menu bar (top right). Allow Screen Recording, Accessibility,
   Input Monitoring and Microphone when macOS asks, then reopen it from the menu bar.
TXT
rm -f "$DMG"
hdiutil create -volname "OpenDive" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
rm -rf "$STAGE"
if [ "$IDENTITY" != "-" ]; then
  codesign --force --sign "$IDENTITY" --timestamp "$DMG"
  if [ -n "${NOTARY_PROFILE:-}" ]; then
    xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" --wait
    xcrun stapler staple "$DMG"
  fi
fi
echo "Done: $DMG"
