#!/usr/bin/env bash
# Generates a random METRICS_TOKEN (48 hex chars = 192 bits) and stores it
#   * in the env file's METRICS_TOKEN= line (default ./.env), and
#   * in secrets/metrics_token (mode 0600) for the Prometheus scraper's
#     `authorization.credentials_file` (see deploy/monitoring/prometheus-scrape.example.yml).
# The token is never printed. Idempotent: an existing non-empty token is kept
# unless --rotate is given. Restart api for a new value to take effect
# (docker compose up -d --no-deps api).
set -euo pipefail
cd "$(dirname "$0")/.."
ENV_FILE="${ENV_FILE:-.env}"
TOKEN_FILE="${TOKEN_FILE:-secrets/metrics_token}"
rotate=0; [ "${1:-}" = "--rotate" ] && rotate=1

[ -f "$ENV_FILE" ] || { echo "env file not found: $ENV_FILE" >&2; exit 1; }
current="$(grep -E '^METRICS_TOKEN=' "$ENV_FILE" | tail -n1 | cut -d= -f2- || true)"
if [ -n "$current" ] && [ "$rotate" -eq 0 ]; then
  echo "METRICS_TOKEN already set in $ENV_FILE (use --rotate to replace it)"
  token="$current"
else
  token="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
  tmp="$(mktemp "${ENV_FILE}.XXXXXX")"
  chmod --reference="$ENV_FILE" "$tmp"
  if grep -qE '^METRICS_TOKEN=' "$ENV_FILE"; then
    # awk with -v would expose nothing in argv beyond the token being written
    # to a private file anyway; pass it through the environment instead.
    TOKEN="$token" awk '/^METRICS_TOKEN=/ {print "METRICS_TOKEN=" ENVIRON["TOKEN"]; next} {print}' "$ENV_FILE" > "$tmp"
  else
    { cat "$ENV_FILE"; printf 'METRICS_TOKEN=%s\n' "$token"; } > "$tmp"
  fi
  mv "$tmp" "$ENV_FILE"
  echo "METRICS_TOKEN written to $ENV_FILE"
fi
umask 077
mkdir -p "$(dirname "$TOKEN_FILE")"
printf '%s' "$token" > "$TOKEN_FILE"
chmod 600 "$TOKEN_FILE"
echo "scraper credentials file: $TOKEN_FILE (0600)"
