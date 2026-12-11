"""Process entrypoint for the OneOne API service.

Run with::

    python -m app.api_server

Uvicorn is started with ``log_config=None`` and ``access_log=False`` so its own
handlers never emit plain-text records — including the access line, which
contains the raw request line and query string — outside the JSON logging
pipeline installed by :func:`app.logging_setup.configure_logging` and its
``sanitize_message`` redaction. The worker process uses the same treatment (see
:func:`app.voice_worker.main`).
"""

from __future__ import annotations

import os

from app.main import app

#: Default bind address/port; the compose service publishes 8000.
_HOST = "0.0.0.0"
_PORT = 8000


def main() -> None:
    import uvicorn

    # ``proxy_headers`` preserves the ``--proxy-headers`` behavior of the
    # previous CLI invocation so a reverse proxy's forwarded client address is
    # honored; ``forwarded_allow_ips`` mirrors ``--forwarded-allow-ips``.
    uvicorn.Server(
        uvicorn.Config(
            app,
            host=_HOST,
            port=_PORT,
            proxy_headers=True,
            forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "*"),
            log_config=None,
            access_log=False,
        )
    ).run()


if __name__ == "__main__":
    main()
