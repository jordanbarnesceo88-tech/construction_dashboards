#!/bin/bash
set -e

echo "[bootstrap] upgrading metadata db..."
superset db upgrade

echo "[bootstrap] ensuring admin user..."
superset fab create-admin \
  --username "${ADMIN_USERNAME:-admin}" \
  --firstname Admin \
  --lastname User \
  --email "${ADMIN_EMAIL:-admin@local}" \
  --password "${ADMIN_PASSWORD:-admin}" || true

echo "[bootstrap] running superset init..."
superset init

PORT="${PORT:-8088}"
echo "[bootstrap] starting gunicorn on :${PORT}..."
exec gunicorn \
  --bind "0.0.0.0:${PORT}" \
  --workers "${GUNICORN_WORKERS:-2}" \
  --timeout "${GUNICORN_TIMEOUT:-120}" \
  --worker-class gthread \
  --threads "${GUNICORN_THREADS:-20}" \
  --forwarded-allow-ips '*' \
  "superset.app:create_app()"
