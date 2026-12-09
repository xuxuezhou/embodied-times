#!/bin/sh
# Run the digest on this Mac every weekday at 11:30 local time, using the Claude Code login
# already on this machine, then push docs/data so GitHub Pages updates.
# Email settings are read from .env in the project folder (SMTP_USER, SMTP_PASSWORD, EMAIL_TO).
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
  <key>StartCalendarInterval</key><array>
$(for d in 1 2 3 4 5; do echo "    <dict><key>Weekday</key><integer>$d</integer><key>Hour</key><integer>11</integer><key>Minute</key><integer>30</integer></dict>"; done)
  </array>
  <key>StandardOutPath</key><string>$DIR/logs/daily.log</string>
  <key>StandardErrorPath</key><string>$DIR/logs/daily.log</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed $PLIST (weekdays 11:30). Logs: $DIR/logs/daily.log"
echo "Run now: launchctl kickstart gui/$(id -u)/$LABEL    Remove: launchctl bootout gui/$(id -u)/$LABEL"
