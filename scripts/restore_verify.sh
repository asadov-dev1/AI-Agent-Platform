#!/usr/bin/env bash
# Proves a database dump is restorable WITHOUT touching the live database:
# restores it into a scratch database, counts tables and users, drops it.
# Usage: scripts/restore_verify.sh path/to/aiagent_X.dump
set -euo pipefail
cd "$(dirname "$0")/.."
DUMP="${1:?usage: restore_verify.sh <dump>}"
[ -f "$DUMP.sha256" ] && sha256sum -c "$DUMP.sha256"
SCRATCH="aiagent_restore_verify"
PSQL='psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1'
docker compose exec -T postgres sh -c "$PSQL -c 'DROP DATABASE IF EXISTS $SCRATCH' -c 'CREATE DATABASE $SCRATCH'"
trap 'docker compose exec -T postgres sh -c "$PSQL -c \"DROP DATABASE IF EXISTS $SCRATCH\"" >/dev/null' EXIT
docker compose exec -T postgres sh -c "pg_restore -U \"\$POSTGRES_USER\" -d $SCRATCH --no-owner" < "$DUMP"
docker compose exec -T postgres sh -c "psql -U \"\$POSTGRES_USER\" -d $SCRATCH -Atc \
  \"select 'tables='||count(*) from information_schema.tables where table_schema='public'; \
    select 'alembic='||version_num from alembic_version; select 'users='||count(*) from users\""
echo "restore verified (scratch database dropped)"
