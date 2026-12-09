#!/bin/sh
# One local run: build the digest with your Claude login, email it, and push the new data.
set -eu
cd "$(dirname "$0")/.."
[ -f .env ] && set -a && . ./.env && set +a
echo "=== $(date) ==="
.venv/bin/python run.py "$@"
if git rev-parse --git-dir >/dev/null 2>&1 && [ -n "$(git status --porcelain docs/data)" ]; then
  git add docs/data && git commit -qm "digest: $(date +%F)" && git push -q && echo "pushed"
fi
