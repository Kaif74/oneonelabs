"""Deterministic carrier adapter for the Linux campaign worker smoke test.

The disposable worker container mounts this module and runs it as ``__main__``.
It patches the shared carrier dialer before Celery starts, so the real worker,
database, Redis queue, recovery loop and shared outbound setup all run while the
carrier request itself stays local and deterministic. It never contacts Twilio.
"""

from __future__ import annotations

import app.campaign_dispatch as dispatch
from app.carrier import DialResult
from app.celery_app import celery_app


def _deterministic_dial(prepared) -> DialResult:
    return DialResult(
        provider_call_id=f"CA_smoke_{prepared.call.id}",
        from_number=prepared.number.number,
        to_number=prepared.call.to_number,
        account_sid=(
            prepared.credentials.account_sid if prepared.credentials is not None else ""
        ),
    )


dispatch.dial_prepared_call = _deterministic_dial


if __name__ == "__main__":
    celery_app.worker_main(
        [
            "worker",
            "--loglevel=WARNING",
            "--queues=campaign",
            "--concurrency=1",
            "--prefetch-multiplier=1",
        ]
    )
