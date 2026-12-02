#!/usr/bin/env bash
# Run psql inside the container, logged in as the user/database from secrets.json.
#
#   ./psql.sh                              # interactive shell
#   ./psql.sh -c "SELECT version();"       # one command
set -euo pipefail
TTY=$([ -t 0 ] && echo "-t" || true)
exec docker exec -i $TTY postgres sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' -- "$@"
