#!/bin/sh
set -eu

# Apply migrations before serving. The API also verifies the database on
# startup, so a failed migration stops the container instead of serving a
# half-initialized schema.
alembic upgrade head

exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port 8000 \
  --proxy-headers \
  --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}"
