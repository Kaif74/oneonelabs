#!/bin/sh
set -eu

# Apply migrations before serving. The API also verifies the database on
# startup, so a failed migration stops the container instead of serving a
# half-initialized schema.
if [ "${ONEONE_RUN_MIGRATIONS:-true}" = "true" ]; then
  alembic upgrade head
fi

exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port 8000 \
  --proxy-headers \
  --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}"
