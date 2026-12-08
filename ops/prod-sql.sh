#!/bin/sh
# Run one read-only SQL query against production through the db-readonly gateway.
# Usage: ops/prod-sql.sh [--csv] "SELECT ..."   (or pipe the query on stdin)
# Reads ROLEWATCH_PROD_SQL_URL and ROLEWATCH_PROD_SQL_PASSWORD from the
# environment, falling back to the repo's .env. See docs/OPERATIONS.md.
set -eu

format=json
if [ "${1:-}" = "--csv" ]; then format=csv; shift; fi

# The main checkout's .env, so the script also works from a git worktree.
env_file="$(dirname "$(git -C "$(dirname "$0")" rev-parse --path-format=absolute --git-common-dir)")/.env"
from_env_file() { [ -f "$env_file" ] && sed -n "s/^$1=//p" "$env_file" | tail -n 1; }
url=${ROLEWATCH_PROD_SQL_URL:-$(from_env_file ROLEWATCH_PROD_SQL_URL || true)}
password=${ROLEWATCH_PROD_SQL_PASSWORD:-$(from_env_file ROLEWATCH_PROD_SQL_PASSWORD || true)}
[ -n "$url" ] && [ -n "$password" ] || {
  echo "Set ROLEWATCH_PROD_SQL_URL and ROLEWATCH_PROD_SQL_PASSWORD" >&2
  exit 2
}

if [ $# -gt 0 ]; then query=$1; else query=$(cat); fi

# Pass the password on stdin so it never appears in the process list.
printf 'user = "agent:%s"\n' "$password" | curl -sS --fail-with-body --max-time 90 -K - \
  --data-urlencode "query=$query" "$url/api/query?format=$format"
echo
