"""Campaign dispatch recovery loop.

Run this as a separate process from the API and the dispatch worker:

    python -m app.campaign_recovery --loop

It re-publishes queued jobs, requeues claims whose lease expired before the
dialing boundary, marks expired in-flight dials ambiguous, and refills queued
work from explicitly started campaigns. It never issues a carrier request
itself. The heartbeat file lets the container health check prove that a
recovery pass completed recently.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import threading
from datetime import UTC, datetime

from app.campaign_dispatch import recover_jobs
from app.core.config import get_settings

logger = logging.getLogger("oneone.campaign.recovery")

_STOP = threading.Event()


def _stop(_signum, _frame) -> None:  # type: ignore[no-untyped-def]
    _STOP.set()


def _write_heartbeat(path: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(datetime.now(UTC).isoformat())
    except OSError:
        logger.warning("Campaign recovery heartbeat could not be written path=%s", path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Campaign dispatch recovery loop")
    parser.add_argument("--loop", action="store_true", help="run continuously")
    parser.add_argument("--interval", type=int, default=None)
    parser.add_argument(
        "--heartbeat-file",
        default="/tmp/oneone-campaign-recovery-heartbeat",
        help="file updated after each successful recovery pass",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    interval = args.interval or get_settings().campaign_recovery_interval_seconds
    while not _STOP.is_set():
        counts = recover_jobs()
        _write_heartbeat(args.heartbeat_file)
        print(json.dumps({"campaigns": counts}, sort_keys=True), flush=True)
        if not args.loop:
            return 0
        _STOP.wait(max(1, interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
