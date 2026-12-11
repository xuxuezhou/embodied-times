#!/bin/sh
# One job, as launchd runs it (see scripts/setup.sh), with the settings in .env:
#   serve    the site and its API (scripts/server.py)
#   build    build the day's digest if arXiv has published a new one; sends nothing
#   deliver  the latest day's notification (or email) if it has not gone out, then new column papers
#   columns  update the conference and journal columns
#   topics   file new papers under topics; on Sundays also merge and split topics
set -eu
cd "$(dirname "$0")/.."
[ -f .env ] && set -a && . ./.env && set +a
job="${1:-build}"
[ "$job" = serve ] || echo "=== $(date) $job ==="
case "$job" in
  serve) exec .venv/bin/python scripts/server.py ;;
  build) exec .venv/bin/python run.py --no-deliver ;;
  deliver) .venv/bin/python run.py --deliver-pending; exec .venv/bin/python run.py --columns-deliver ;;
  columns) exec .venv/bin/python run.py --columns ;;
  topics) if [ "$(date +%u)" = 7 ]; then exec .venv/bin/python run.py --topics --consolidate; else exec .venv/bin/python run.py --topics; fi ;;
  *) echo "unknown job: $job" >&2; exit 2 ;;
esac
