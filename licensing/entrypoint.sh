#!/bin/sh
set -eu

# Apply the service's own migrations before serving. The signing keyring is
# mounted at runtime and is never part of the image.
alembic upgrade head

exec uvicorn license_service.api:app \
  --host 0.0.0.0 \
  --port "${ONEONE_LICENSE_PORT:-8100}" \
  --proxy-headers \
  --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}"
