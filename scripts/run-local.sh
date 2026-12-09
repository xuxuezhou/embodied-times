#!/bin/sh
# One local run: build the digest with your Claude login, push the new data, then deliver it (push notification, or email if enabled).
set -eu
cd "$(dirname "$0")/.."
[ -f .env ] && set -a && . ./.env && set +a
echo "=== $(date) ==="
.venv/bin/python run.py --no-deliver "$@"
if git rev-parse --git-dir >/dev/null 2>&1 && [ -n "$(git status --porcelain docs/data)" ]; then
  git add docs/data && git commit -qm "digest: $(date +%F)" && git pull -q --rebase && git push -q && echo "pushed"
  .venv/bin/python run.py --deliver
fi
