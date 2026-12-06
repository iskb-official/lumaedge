#!/bin/zsh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_SUPPORT="$HOME/Library/Application Support/LumaEdge"
VENV_DIR="$APP_SUPPORT/venv"
LOG_DIR="$HOME/Library/Logs"
APP_BUNDLE="/Applications/LumaEdge.app"

echo "=== Installing LumaEdge for macOS ==="
echo "Author: Md Shakib Hasan (https://www.aiedtech.org)"
echo ""

# Stop any running LumaEdge instance cleanly before reinstalling
curl -fsS -X POST "http://127.0.0.1:8765/api/quit" -d "{}" >/dev/null 2>&1 || true

PYTHON_BIN=""
for candidate in \
  "$(command -v python3 || true)" \
  "/opt/homebrew/bin/python3" \
  "/usr/local/bin/python3" \
  "/Library/Frameworks/Python.framework/Versions/Current/bin/python3"
do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then
    if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      PYTHON_BIN="$candidate"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo "Error: Python 3.10+ is required. Install it from https://www.python.org/downloads/macos/ or 'brew install python'."
  exit 1
fi

echo "Using Python: $PYTHON_BIN"
mkdir -p "$APP_SUPPORT" "$LOG_DIR"

echo "Creating isolated virtual environment at: $VENV_DIR"
"$PYTHON_BIN" -m venv "$VENV_DIR"

echo "Installing LumaEdge + macOS menu bar dependencies..."
if ! "$VENV_DIR/bin/python" -m pip install "${PROJECT_DIR}[menubar]"; then
  echo "Warning: menu bar optional dependency failed; installing core LumaEdge package..."
  "$VENV_DIR/bin/python" -m pip install "$PROJECT_DIR"
fi

echo "Building $APP_BUNDLE ..."
rm -rf "$APP_BUNDLE"

LAUNCHER_SH="$APP_SUPPORT/launch_lumaedge.sh"
cat > "$LAUNCHER_SH" <<EOF
#!/bin/zsh
URL="http://127.0.0.1:8765"
if curl -fsS --max-time 0.4 "\$URL/api/status" >/dev/null 2>&1; then
  open "\$URL"
  exit 0
fi

nohup "$VENV_DIR/bin/python" -m lumaedge.webapp --no-browser > "$LOG_DIR/LumaEdge.log" 2>&1 < /dev/null &
for _ in {1..20}; do
  if curl -fsS --max-time 0.3 "\$URL/api/status" >/dev/null 2>&1; then
    break
  fi
  sleep 0.15
done
open "\$URL"
EOF
chmod +x "$LAUNCHER_SH"

TMP_SCPT="$(mktemp /tmp/lumaedge_launcher.XXXXXX.applescript)"
cat > "$TMP_SCPT" <<EOF
do shell script "/bin/zsh " & quoted form of "$LAUNCHER_SH"
EOF
osacompile -o "$APP_BUNDLE" "$TMP_SCPT"
rm -f "$TMP_SCPT"

if [ -f "$PROJECT_DIR/assets/lumaedge.icns" ]; then
  rm -f "$APP_BUNDLE/Contents/Resources/Assets.car"
  cp "$PROJECT_DIR/assets/lumaedge.icns" "$APP_BUNDLE/Contents/Resources/applet.icns"
fi

PLIST="$APP_BUNDLE/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Delete :CFBundleIconName" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Set :CFBundleIconFile applet.icns" "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :CFBundleIconFile string applet.icns" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :CFBundleName LumaEdge" "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :CFBundleName string LumaEdge" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier org.aiedtech.lumaedge" "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :CFBundleIdentifier string org.aiedtech.lumaedge" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :LSUIElement true" "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :LSUIElement bool true" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :NSScreenCaptureUsageDescription LumaEdge captures screen edges to sync your ARGB LED strip." "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :NSScreenCaptureUsageDescription string LumaEdge captures screen edges to sync your ARGB LED strip." "$PLIST"

touch "$APP_BUNDLE"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$APP_BUNDLE" >/dev/null 2>&1 || true

echo ""
echo "Done! You can now:"
echo "  1. Open 'LumaEdge' from Spotlight (Cmd+Space) or /Applications/LumaEdge.app"
echo "  2. Or run from Terminal: \"$VENV_DIR/bin/lumaedge\""
echo ""
read -r "REPLY?Press Enter to launch LumaEdge now (or Ctrl+C to finish)..." || true
open "$APP_BUNDLE"
