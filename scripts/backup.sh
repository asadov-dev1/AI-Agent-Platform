#!/usr/bin/env bash
# Consistent backup of the platform's durable state:
#   * PostgreSQL (custom-format dump, includes pgvector data)
#   * the uploaded-files volume (tar)
# Redis is NOT backed up: it holds only ephemeral state (rate limits,
# token revocation, the Celery broker) -- see ARCHITECTURE.md.
#
# Usage: scripts/backup.sh [backup_dir]    (default: ./backups)
# Each artefact gets a .sha256; the dump is verified by listing its TOC.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:-./backups}"; mkdir -p "$OUT"
TS=$(date +%Y%m%d_%H%M%S)
PROJECT="${COMPOSE_PROJECT_NAME:-$(basename "$PWD" | tr '[:upper:]' '[:lower:]')}"

DUMP="$OUT/aiagent_${TS}.dump"
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$DUMP"
docker compose exec -T postgres pg_restore --list < "$DUMP" > /dev/null   # fails on a corrupt dump
sha256sum "$DUMP" > "$DUMP.sha256"

FILES="$OUT/aiagent_files_${TS}.tar.gz"
docker run --rm -v "${PROJECT}_file_data:/data:ro" -v "$(cd "$OUT" && pwd):/out" alpine \
  sh -c "tar -czf /out/$(basename "$FILES") -C /data . && chown $(id -u):$(id -g) /out/$(basename "$FILES")"
sha256sum "$FILES" > "$FILES.sha256"
chmod 600 "$DUMP" "$FILES"
echo "backup ok: $DUMP  $FILES"
