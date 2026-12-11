#!/bin/sh
# Install The Embodied Times on this Mac: the site and its API, the daily jobs, and a private https address on your
# tailnet. Safe to run again: it converges to the same setup (after a git pull, or after editing config.yaml).
#
#   sh scripts/setup.sh              install or update
#   sh scripts/setup.sh --uninstall  remove the launchd jobs and the Tailscale address; your data stays
#
# Needs: macOS, Python 3.10+, Claude Code signed in to your subscription (`claude`), Tailscale signed in.
set -eu
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR"
PORT=8791
PREFIX="com.embodied-times"
JOBS="serve build deliver columns topics"
AGENTS="${LAUNCH_AGENTS:-$HOME/Library/LaunchAgents}"  # LAUNCH_AGENTS and DRY_RUN=1: write the plists only (tests)
DRY="${DRY_RUN:-0}"

say() { printf '%s\n' "$*"; }
die() { printf 'setup: %s\n' "$*" >&2; exit 1; }
tailscale_cli() {
  command -v tailscale 2>/dev/null || { [ -x /Applications/Tailscale.app/Contents/MacOS/Tailscale ] && echo /Applications/Tailscale.app/Contents/MacOS/Tailscale; } || true
}

if [ "${1:-}" = "--uninstall" ]; then
  for job in $JOBS; do
    launchctl bootout "gui/$(id -u)/$PREFIX.$job" 2>/dev/null || true
    rm -f "$AGENTS/$PREFIX.$job.plist"
  done
  TS="$(tailscale_cli)"
  [ -n "$TS" ] && "$TS" serve --https=443 off 2>/dev/null || true
  say "Removed the jobs and the Tailscale address. Your data (docs/data, state, config.yaml, .env) is untouched."
  exit 0
fi

# ------------------------------------------------------------ what this Mac needs
[ "$(uname)" = Darwin ] || die "this setup is for macOS (launchd)"
PY="$(command -v python3 || true)"
[ -n "$PY" ] && "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "install Python 3.10 or newer (brew install python)"
CLAUDE="$(command -v claude || true)"
[ -n "$CLAUDE" ] || die "install Claude Code and sign in with your subscription: https://claude.com/claude-code, then run: claude"
TS="$(tailscale_cli)"
[ -n "$TS" ] || [ "$DRY" = 1 ] || die "install Tailscale and sign in: https://tailscale.com/download/mac"

# ------------------------------------------------------------ Python, config, keys
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/pip install -q --disable-pip-version-check -r requirements.txt
if [ ! -f config.yaml ]; then
  cp config.example.yaml config.yaml
  say "Made config.yaml. Write your research interests in it (interests:), then run this again."
fi
[ -f .env ] || cp .env.example .env
mkdir -p logs state docs/data
.venv/bin/python -c 'from digest import notify; notify.ensure_key()'

# ------------------------------------------------------------ the https address: https://<mac>.<tailnet>.ts.net
SITE="http://localhost:$PORT"
if [ "$DRY" != 1 ]; then
  NAME="$("$TS" status --json | .venv/bin/python -c 'import json, sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')" \
    || die "Tailscale is not signed in: open the Tailscale app and sign in, then run this again"
  SITE="https://$NAME"
fi
grep -v '^SITE_URL=' .env > .env.tmp || true
printf 'SITE_URL=%s\n' "$SITE" >> .env.tmp
mv .env.tmp .env
chmod 600 .env

# ------------------------------------------------------------ launchd jobs
# serve: always on. build: every 2 hours, builds a day once arXiv has published it. deliver: 08:00, the day's
# notification and new column papers. columns: 04:00. topics: 05:00 (Sundays also merge and split topics).
when() {
  case "$1" in
    serve) echo "<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>" ;;
    build) echo "<key>RunAtLoad</key><true/><key>StartInterval</key><integer>7200</integer>" ;;
    deliver) echo "<key>StartCalendarInterval</key><dict><key>Hour</key><integer>8</integer><key>Minute</key><integer>0</integer></dict>" ;;
    columns) echo "<key>StartCalendarInterval</key><dict><key>Hour</key><integer>4</integer><key>Minute</key><integer>0</integer></dict>" ;;
    topics) echo "<key>StartCalendarInterval</key><dict><key>Hour</key><integer>5</integer><key>Minute</key><integer>0</integer></dict>" ;;
  esac
}
mkdir -p "$AGENTS"
for job in $JOBS; do
  cat > "$AGENTS/$PREFIX.$job.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$PREFIX.$job</string>
  <key>ProgramArguments</key><array><string>/bin/sh</string><string>$DIR/scripts/run-local.sh</string><string>$job</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$(dirname "$CLAUDE"):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  $(when "$job")
  <key>StandardOutPath</key><string>$DIR/logs/$job.log</string>
  <key>StandardErrorPath</key><string>$DIR/logs/$job.log</string>
</dict></plist>
PL
  plutil -lint -s "$AGENTS/$PREFIX.$job.plist" || die "bad plist for $job"
  if [ "$DRY" != 1 ]; then
    launchctl bootout "gui/$(id -u)/$PREFIX.$job" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$AGENTS/$PREFIX.$job.plist"
  fi
done
[ "$DRY" = 1 ] && { say "Dry run: wrote the plists to $AGENTS."; exit 0; }

# ------------------------------------------------------------ check, and publish on the tailnet
for _ in 1 2 3 4 5 6 7 8 9 10; do curl -sf -o /dev/null "http://127.0.0.1:$PORT/api/health" && break; sleep 1; done
curl -sf -o /dev/null "http://127.0.0.1:$PORT/api/health" || die "the server did not start; see logs/serve.log"
"$TS" serve --bg "$PORT" >/dev/null || die "tailscale serve failed. If it asks to enable HTTPS for your tailnet, open the link it printed, then run this again"

say ""
say "Done. Open this on each device (signed in to the same Tailscale account):"
say ""
say "    $SITE"
say ""
say "iPhone or iPad: open it in Safari, Share → Add to Home Screen, open it from the Home Screen, then Settings → Turn on."
say "The first digest is built when arXiv publishes the next weekday's papers. Logs: $DIR/logs/"
