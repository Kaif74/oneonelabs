"""Celery task entry point for durable recording retrieval and deletion."""

from __future__ import annotations

from app.celery_app import celery_app
from app.core.config import get_settings
from app.recording_jobs import process_recording_job as _process_recording_job

settings = get_settings()


@celery_app.task(
    name="oneone.recordings.process_job",
    bind=True,
    max_retries=0,
    acks_late=True,
    soft_time_limit=max(30, settings.recording_job_lease_seconds - 5),
    time_limit=max(31, settings.recording_job_lease_seconds - 1),
)
def process_recording_job(self, job_id: str, workspace_id: str) -> dict:
    """Process one recording job; repeated delivery is safe."""

    return _process_recording_job(job_id, workspace_id)
