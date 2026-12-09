#!/bin/sh
# One local run. "sh run-local.sh": build the digest with your Claude login if a new day is ready, and push the new
# data; it sends nothing. "sh run-local.sh deliver" (08:00): deliver the latest day if it has not gone out yet
# (push notification, or email if enabled), and push the mark.
set -eu
cd "$(dirname "$0")/.."
[ -f .env ] && set -a && . ./.env && set +a
echo "=== $(date) ${1:-build} ==="
publish() {  # commit docs/data, if this folder is a git repo and it changed, and push it
  if git rev-parse --git-dir >/dev/null 2>&1 && [ -n "$(git status --porcelain docs/data)" ]; then
    git add docs/data && git commit -qm "$1" && git pull -q --rebase && git push -q && echo "pushed"
  fi
}
if [ "${1:-}" = deliver ]; then
  status=0
  .venv/bin/python run.py --deliver-pending || status=$?
  publish "delivered: $(date +%F)"  # also after a channel failed partway: the mark was written before sending
  exit $status
else
  .venv/bin/python run.py --no-deliver "$@"
  publish "digest: $(date +%F)"
fi
