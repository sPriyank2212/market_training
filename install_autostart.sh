#!/bin/bash
# Install / remove the login agent that keeps signals/signals.xlsx updated from Safari.
#   ./install_autostart.sh            install and start now
#   ./install_autostart.sh uninstall  stop and remove
set -e
LABEL="com.local.alphaedge-signals"
DIR="$(cd "$(dirname "$0")" && pwd)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGDIR="$DIR/signals/logs"
UID_=$(id -u)

launchctl bootout "gui/$UID_/$LABEL" 2>/dev/null || true
if [ "$1" = "uninstall" ]; then rm -f "$PLIST"; echo "removed $LABEL"; exit 0; fi

PY="$DIR/backtest/.venv/bin/python"
[ -x "$PY" ] || { echo "missing $PY"; exit 1; }
mkdir -p "$LOGDIR" "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>$PY</string><string>-u</string><string>$DIR/live_signals.py</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$LOGDIR/live_signals.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/live_signals.err.log</string>
</dict></plist>
PL
launchctl bootstrap "gui/$UID_" "$PLIST"
echo "installed $LABEL - logs in $LOGDIR"
