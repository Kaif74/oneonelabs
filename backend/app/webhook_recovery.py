"""Webhook delivery recovery loop.

Run this as a separate process from the API and the delivery worker::

    python -m app.webhook_recovery --loop

It requeues expired leases and republishes queued jobs whose wake-up was lost.
It never sends a request itself, and it never republishes a ``blocked`` row that
a restore parked for operator review. The heartbeat file lets the container
health check prove that a recovery pass completed recently.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import threading
from datetime import UTC, datetime

from app.core.config import get_settings
from app.webhook_delivery import recover_deliveries

logger = logging.getLogger("oneone.webhooks.recovery")

_STOP = threading.Event()


def _stop(_signum, _frame) -> None:  # type: ignore[no-untyped-def]
    _STOP.set()


def _write_heartbeat(path: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(datetime.now(UTC).isoformat())
    except OSError:
        logger.warning("Webhook recovery heartbeat could not be written path=%s", path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Webhook delivery recovery loop")
    parser.add_argument("--loop", action="store_true", help="run continuously")
    parser.add_argument("--interval", type=int, default=None)
    parser.add_argument(
        "--heartbeat-file",
        default="/tmp/oneone-webhook-recovery-heartbeat",
        help="file updated after each successful recovery pass",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    interval = args.interval or get_settings().webhook_delivery_recovery_interval_seconds
    while not _STOP.is_set():
        try:
            counts = recover_deliveries()
        except Exception:
            logger.exception("Webhook recovery pass failed")
            if not args.loop:
                return 1
            _STOP.wait(max(1, interval))
            continue
        _write_heartbeat(args.heartbeat_file)
        print(json.dumps({"webhooks": counts}, sort_keys=True), flush=True)
        if not args.loop:
            return 0
        _STOP.wait(max(1, interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
