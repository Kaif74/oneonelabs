#!/bin/sh
set -eu

# Apply migrations before serving. The API also verifies the database on
# startup, so a failed migration stops the container instead of serving a
# half-initialized schema.
if [ "${ONEONE_RUN_MIGRATIONS:-true}" = "true" ]; then
  alembic upgrade head
fi

# ``app.api_server`` runs uvicorn with ``log_config=None`` and
# ``access_log=False`` so uvicorn's own logs — including the access line that
# carries the raw request line and query string — stay inside the JSON logging
# pipeline (and its redaction) instead of being written as plain text. It also
# sets ``proxy_headers``/``forwarded_allow_ips`` for the reverse proxy.
exec python -m app.api_server
