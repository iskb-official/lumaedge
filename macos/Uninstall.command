#!/bin/zsh
set -euo pipefail

APP_BUNDLE="/Applications/LumaEdge.app"
APP_SUPPORT="$HOME/Library/Application Support/LumaEdge"

curl -fsS -X POST "http://127.0.0.1:8765/api/quit" -d "{}" >/dev/null 2>&1 || true

rm -rf "$APP_BUNDLE"
rm -rf "$APP_SUPPORT/venv" "$APP_SUPPORT/launch_lumaedge.sh"

echo "Removed $APP_BUNDLE and its virtual environment."
echo "Saved settings kept at: $APP_SUPPORT/config.json (delete manually if desired)."
