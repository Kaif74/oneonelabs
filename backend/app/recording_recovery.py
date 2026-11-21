"""Recover recording jobs and schedule media retention without carrier I/O.

Run with --loop as a supervised service. A failed pass does not terminate the
loop, and its health heartbeat advances only after a successful pass.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import threading
from datetime import UTC, datetime

from app.core.config import get_settings
from app.recording_jobs import recover_jobs
from app.recordings import expire_recordings

logger = logging.getLogger("oneone.recordings.recovery")

_STOP = threading.Event()


def _stop(_signum, _frame) -> None:  # type: ignore[no-untyped-def]
    _STOP.set()


def _write_heartbeat(path: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(datetime.now(UTC).isoformat())
    except OSError:
        logger.warning("Recording recovery heartbeat could not be written path=%s", path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Recording lifecycle recovery loop")
    parser.add_argument("--loop", action="store_true", help="run continuously")
    parser.add_argument("--interval", type=int, default=None)
    parser.add_argument(
        "--heartbeat-file",
        default="/tmp/oneone-recording-recovery-heartbeat",
        help="file updated after each successful recovery pass",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    interval = args.interval or get_settings().recording_recovery_interval_seconds
    while not _STOP.is_set():
        try:
            counts = recover_jobs()
            counts["retention"] = expire_recordings()
        except Exception:
            logger.exception("Recording recovery pass failed")
            if not args.loop:
                return 1
            _STOP.wait(max(1, interval))
            continue
        _write_heartbeat(args.heartbeat_file)
        print(json.dumps({"recordings": counts}, sort_keys=True), flush=True)
        if not args.loop:
            return 0
        _STOP.wait(max(1, interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
