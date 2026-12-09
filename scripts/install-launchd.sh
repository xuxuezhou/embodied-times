#!/bin/sh
# Check for a new digest on this Mac every 2 hours, using the Claude Code login already on this machine.
# A run that builds a day pushes docs/data so GitHub Pages updates, then delivers it.
# Push and email settings are read from .env in the project folder (see .env.example).
set -eu
DIR="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="com.embodiedtimes.daily"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
CLAUDE_DIR="$(dirname "$(command -v claude)")"
mkdir -p "$HOME/Library/LaunchAgents" "$DIR/logs"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/sh</string><string>$DIR/scripts/run-local.sh</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$CLAUDE_DIR:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>StartInterval</key><integer>7200</integer>
  <key>StandardOutPath</key><string>$DIR/logs/daily.log</string>
  <key>StandardErrorPath</key><string>$DIR/logs/daily.log</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed $PLIST (every 2 hours). Logs: $DIR/logs/daily.log"
echo "Run now: launchctl kickstart gui/$(id -u)/$LABEL    Remove: launchctl bootout gui/$(id -u)/$LABEL"
