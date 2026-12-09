#!/bin/sh
# Migrate (once, under an advisory lock, safe with many replicas), then serve.
set -eu

if [ "${FLE_MIGRATE_ON_START:-true}" = "true" ]; then
  if [ "${FLE_ENABLE_RLS:-false}" = "true" ]; then
    fle-migrate upgrade --rls
  else
    fle-migrate upgrade
  fi
fi

exec uvicorn "${FLE_APP}" \
  --host 0.0.0.0 --port "${PORT:-8000}" \
  --proxy-headers --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-127.0.0.1}" \
  --no-server-header
