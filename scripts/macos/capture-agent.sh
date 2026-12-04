#!/bin/bash
# Keeps the capture server (python -m tracker capture) running on this Mac, so the Chrome extension always has
# somewhere to send cars. It starts at login and restarts if it stops. Logs go to logs/capture.log.
#
#   scripts/macos/capture-agent.sh install     # set it up (again) and start it now
#   scripts/macos/capture-agent.sh status      # is it running?
#   scripts/macos/capture-agent.sh uninstall   # stop it and remove it
#
# Uses .venv/bin/python in the repository unless PYTHON is set.
set -euo pipefail

DIR="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${PYTHON:-$DIR/.venv/bin/python}"
LABEL="com.fin.cartracker.capture"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
STATUS_URL="http://127.0.0.1:8765/status"

status() {
  if curl -fsS --max-time 3 "$STATUS_URL" >/dev/null 2>&1; then
    echo "Capture server is running ($STATUS_URL)."
  else
    echo "Capture server isn't answering. See $DIR/logs/capture.log"
    return 1
  fi
}

case "${1:-install}" in
  install)
    [ -x "$PY" ] || { echo "No Python at $PY. Create the venv first, or run with PYTHON=/path/to/python."; exit 1; }
    mkdir -p "$DIR/logs" "$HOME/Library/LaunchAgents"
    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string><string>-u</string><string>-m</string><string>tracker</string><string>capture</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$DIR/logs/capture.log</string>
  <key>StandardErrorPath</key><string>$DIR/logs/capture.log</string>
</dict>
</plist>
EOF
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "Installed $PLIST"
    sleep 3
    status
    ;;
  uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Removed $LABEL."
    ;;
  status)
    status
    ;;
  *)
    echo "Usage: $0 [install|status|uninstall]"; exit 2
    ;;
esac
