#!/bin/sh
set -eu

for directory in data state logs reports; do
    if [ ! -d "$directory" ] || [ ! -w "$directory" ] || [ ! -x "$directory" ]; then
        printf >&2 'Cannot access /app/%s as UID:GID %s:%s. Check the bind mount permissions and SR_RUN_AS (docs/installation.md).\n' \
            "$directory" "$(id -u)" "$(id -g)"
        exit 1
    fi
done

mkdir -p data/backups
.venv/bin/python -m backend.storage migrate
exec node frontend/dist-server/production.js
