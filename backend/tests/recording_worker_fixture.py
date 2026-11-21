"""Deterministic carrier/storage adapters for a recording worker smoke test.

A disposable worker container can mount this module and run it as ``__main__``.
It patches the recording worker's carrier start, media download and provider
delete with local, deterministic behavior before Celery starts, so the real
worker, database, Redis queue, durable jobs and private storage all run while the
carrier stays local. It never contacts Twilio or AWS.
"""

from __future__ import annotations

from app import recording_jobs
from app.celery_app import celery_app
from app.recording_carrier import RecordingStartResult

_MEDIA = b"oneone-recording-smoke-media" * 16


def _deterministic_start(credentials, call_sid, *, status_callback_url):
    return RecordingStartResult(
        recording_sid=f"RE_smoke_{call_sid}",
        status="in-progress",
        channels="dual",
        source="StartCallRecordingAPI",
        track="both",
        duration_sec=0,
        account_sid=credentials.account_sid,
    )


def _deterministic_download(credentials, recording_sid, **kwargs) -> bytes:
    return _MEDIA


def _deterministic_delete(credentials, recording_sid, **kwargs) -> bool:
    return True


recording_jobs.start_call_recording = _deterministic_start
recording_jobs.download_recording = _deterministic_download
recording_jobs.delete_call_recording = _deterministic_delete


if __name__ == "__main__":
    celery_app.worker_main(
        [
            "worker",
            "--loglevel=WARNING",
            "--queues=recordings",
            "--concurrency=1",
            "--prefetch-multiplier=1",
        ]
    )
