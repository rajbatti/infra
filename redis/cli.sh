#!/usr/bin/env bash
# Run redis-cli inside the container, logged in as the user from secrets.json.
#
#   ./cli.sh              # interactive shell
#   ./cli.sh ping         # one command
#   ./cli.sh info memory
set -euo pipefail
TTY=$([ -t 0 ] && echo "-t" || true)
exec docker exec -i $TTY redis sh -c \
  'redis-cli -h 127.0.0.1 --user "$REDIS_USERNAME" --no-auth-warning "$@"' -- "$@"
