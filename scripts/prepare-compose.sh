#!/bin/sh
# Run as the host account that will own the Compose runtime files.
set -eu
cd "$(dirname "$0")/.."

uid=$(id -u)
if [ "$uid" -eq 0 ]; then
    printf >&2 'Run this setup as the host installation user.\n'
    exit 1
fi

mkdir -p data state logs reports
if [ -f .env ]; then
    # Keep any existing Compose assignment. Check readability before appending.
    if grep -Eq '^[[:space:]]*(export[[:space:]]+)?SR_RUN_AS[[:space:]]*[=:]' .env; then
        exit 0
    else
        status=$?
        if [ "$status" -ne 1 ]; then
            exit "$status"
        fi
    fi
fi
umask 077
printf '\nSR_RUN_AS=%s:%s\n' "$uid" "$(id -g)" >> .env
