#!/bin/zsh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
BUILD_VENV="$PROJECT_DIR/build/dmg_venv"
DIST_DIR="$PROJECT_DIR/dist"
STAGE_DIR="$PROJECT_DIR/build/dmg_stage"
ARCH="$(uname -m)"
DMG_NAME="LumaEdge-1.0.0-${ARCH}.dmg"
DMG_PATH="$DIST_DIR/$DMG_NAME"
SIGN_ID="${CODESIGN_IDENTITY:--}"

echo "=== Building standalone LumaEdge.app + $DMG_NAME ==="

mkdir -p "$PROJECT_DIR/build" "$DIST_DIR"
if [ ! -x "$BUILD_VENV/bin/python" ]; then
  python3 -m venv "$BUILD_VENV"
fi

"$BUILD_VENV/bin/python" -m pip install --upgrade pip >/dev/null
"$BUILD_VENV/bin/python" -m pip install "${PROJECT_DIR}[menubar]" pyinstaller >/dev/null

rm -rf "$PROJECT_DIR/build/pyinstaller" "$PROJECT_DIR/build/LumaEdge.app" "$STAGE_DIR"

export PYINSTALLER_CONFIG_DIR="/tmp/pyinstaller_cache"
mkdir -p "$PYINSTALLER_CONFIG_DIR"

"$BUILD_VENV/bin/pyinstaller" \
  --noconfirm \
  --clean \
  --windowed \
  --onedir \
  --name "LumaEdge" \
  --icon "$PROJECT_DIR/assets/lumaedge.icns" \
  --osx-bundle-identifier "org.aiedtech.lumaedge" \
  --distpath "$PROJECT_DIR/build" \
  --workpath "$PROJECT_DIR/build/pyinstaller" \
  --specpath "$PROJECT_DIR/build" \
  --add-data "$PROJECT_DIR/src/lumaedge/webapp_ui.html:lumaedge" \
  --add-data "$PROJECT_DIR/src/lumaedge/icon.png:lumaedge" \
  --hidden-import "WebKit" \
  --hidden-import "ScreenCaptureKit" \
  --hidden-import "CoreMedia" \
  --hidden-import "rumps" \
  --hidden-import "objc" \
  --hidden-import "AppKit" \
  --hidden-import "Foundation" \
  --hidden-import "serial.tools.list_ports_osx" \
  "$SCRIPT_DIR/entry.py"

APP_BUNDLE="$PROJECT_DIR/build/LumaEdge.app"
PLIST="$APP_BUNDLE/Contents/Info.plist"

/usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName LumaEdge" "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string LumaEdge" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString 1.0.0" "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :CFBundleShortVersionString string 1.0.0" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion 1.0.0" "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :CFBundleVersion string 1.0.0" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :LSUIElement false" "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :LSUIElement bool false" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :NSHighResolutionCapable true" "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :NSHighResolutionCapable bool true" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :NSScreenCaptureUsageDescription LumaEdge captures screen edges to sync your ARGB LED strip." "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :NSScreenCaptureUsageDescription string LumaEdge captures screen edges to sync your ARGB LED strip." "$PLIST"
/usr/libexec/PlistBuddy -c "Set :NSAudioCaptureUsageDescription LumaEdge captures system audio to drive sound-reactive LED effects." "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :NSAudioCaptureUsageDescription string LumaEdge captures system audio to drive sound-reactive LED effects." "$PLIST"

# Sign inside-out (nested binaries/libraries first, then main executable, then bundle)
find "$APP_BUNDLE/Contents" -type f \( -name "*.dylib" -o -name "*.so" \) -exec codesign --force --sign "$SIGN_ID" {} +
codesign --force --sign "$SIGN_ID" "$APP_BUNDLE/Contents/MacOS/LumaEdge"
codesign --force --sign "$SIGN_ID" "$APP_BUNDLE"

mkdir -p "$STAGE_DIR"
cp -R "$APP_BUNDLE" "$STAGE_DIR/LumaEdge.app"
ln -s /Applications "$STAGE_DIR/Applications"
cp "$PROJECT_DIR/README.md" "$STAGE_DIR/README.md"

rm -f "$DMG_PATH"
hdiutil create \
  -volname "LumaEdge" \
  -srcfolder "$STAGE_DIR" \
  -ov \
  -format UDZO \
  "$DMG_PATH"

echo "Built: $DMG_PATH"
ls -lh "$DMG_PATH"
