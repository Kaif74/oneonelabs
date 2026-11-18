"""Celery task entry point for durable campaign dispatch."""

from __future__ import annotations

from app.campaign_dispatch import process_job
from app.celery_app import celery_app
from app.core.config import get_settings

settings = get_settings()


@celery_app.task(
    name="oneone.campaign.process_job",
    bind=True,
    max_retries=0,
    acks_late=True,
    soft_time_limit=max(30, settings.campaign_job_lease_seconds - 5),
    time_limit=max(31, settings.campaign_job_lease_seconds - 1),
)
def process_campaign_job(self, job_id: str, workspace_id: str) -> dict:
    """Process one campaign job; repeated delivery is safe."""

    return process_job(job_id, workspace_id)
