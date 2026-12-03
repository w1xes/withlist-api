#!/usr/bin/env bash
# Runs "alembic upgrade head" from the published image against the database of the current GitHub
# environment. Variables are handed to the container by name, so no value is on a command line.
set -euo pipefail

: "${MIGRATION_IMAGE:?MIGRATION_IMAGE is empty}"

for name in DB_HOST DB_USER DB_PASSWORD DB_NAME; do
  if [ -z "${!name:-}" ]; then
    echo "$name is empty: set the secret MIGRATION_$name in this GitHub environment" >&2
    exit 1
  fi
done

echo "Running 'alembic upgrade head' from $MIGRATION_IMAGE"
docker run --rm \
  --env DB_HOST \
  --env DB_PORT \
  --env DB_USER \
  --env DB_PASSWORD \
  --env DB_NAME \
  --env DB_SSLMODE \
  "$MIGRATION_IMAGE" alembic upgrade head
echo "Migrations applied"
