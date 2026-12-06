#!/bin/bash
# Runs `python -m tracker run` every hour on this Mac (a LaunchAgent). Each run reads only the searches that are due
# (every_hours / every_days / quick_every_hours in tracker.toml), within each site's daily_page_loads, and skips
# itself if the previous run is still going. Logs go to logs/collect.log.
#
#   scripts/macos/collect-agent.sh install     # set it up (again)
#   scripts/macos/collect-agent.sh status      # is it loaded, and the end of the log
#   scripts/macos/collect-agent.sh uninstall   # stop it and remove it
#
# It runs alongside any existing daily agent (com.fin.cartracker.run). Once this one is working, remove the daily
# one so the two don't both run at 10am: launchctl bootout gui/$(id -u)/com.fin.cartracker.run
# The Mac must be awake: a run missed while it sleeps happens at the next hour after it wakes.
#
# Uses .venv/bin/python in the repository unless PYTHON is set. EVERY sets the interval in seconds (default 3600).
set -euo pipefail

DIR="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${PYTHON:-$DIR/.venv/bin/python}"
EVERY="${EVERY:-3600}"
LABEL="com.fin.cartracker.collect"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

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
    <string>$PY</string><string>-u</string><string>-m</string><string>tracker</string><string>run</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>StartInterval</key><integer>$EVERY</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$DIR/logs/collect.log</string>
  <key>StandardErrorPath</key><string>$DIR/logs/collect.log</string>
</dict>
</plist>
EOF
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "Installed $PLIST: python -m tracker run every $EVERY seconds. Log: $DIR/logs/collect.log"
    ;;
  uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Removed $LABEL."
    ;;
  status)
    launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -E "state|last exit" || echo "$LABEL isn't loaded."
    tail -n 20 "$DIR/logs/collect.log" 2>/dev/null || true
    ;;
  *)
    echo "Usage: $0 [install|status|uninstall]"; exit 2
    ;;
esac
