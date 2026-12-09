#!/bin/sh
# Check for a new digest on this Mac every 2 hours, using the Claude Code login already on this machine, and
# deliver it at 08:00 the next morning (this Mac's time zone). A run that builds a day pushes docs/data so GitHub
# Pages updates; launchd runs a missed job when the Mac wakes.
# Push and email settings are read from .env in the project folder (see .env.example).
set -eu
DIR="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="com.embodiedtimes.daily"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DELIVER_LABEL="com.embodiedtimes.deliver"
DELIVER_PLIST="$HOME/Library/LaunchAgents/$DELIVER_LABEL.plist"
CLAUDE_DIR="$(dirname "$(command -v claude)")"
mkdir -p "$HOME/Library/LaunchAgents" "$DIR/logs"
cat > "$DELIVER_PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$DELIVER_LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/sh</string><string>$DIR/scripts/run-local.sh</string><string>deliver</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>8</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>$DIR/logs/daily.log</string>
  <key>StandardErrorPath</key><string>$DIR/logs/daily.log</string>
</dict></plist>
PL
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
for l in "$LABEL" "$DELIVER_LABEL"; do
  launchctl bootout "gui/$(id -u)/$l" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/$l.plist"
done
echo "Installed $PLIST (build, every 2 hours) and $DELIVER_PLIST (deliver, 08:00). Logs: $DIR/logs/daily.log"
echo "Run now: launchctl kickstart gui/$(id -u)/$LABEL    Remove: launchctl bootout gui/$(id -u)/$LABEL; launchctl bootout gui/$(id -u)/$DELIVER_LABEL"
