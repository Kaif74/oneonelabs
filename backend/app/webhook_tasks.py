"""Celery task entry point for durable webhook delivery."""

from __future__ import annotations

from app.celery_app import celery_app
from app.core.config import get_settings
from app.webhook_delivery import process_delivery_job as _process_delivery_job

settings = get_settings()


@celery_app.task(
    name="oneone.webhook.process_delivery",
    bind=True,
    max_retries=0,
    acks_late=True,
    soft_time_limit=max(30, settings.webhook_delivery_lease_seconds - 5),
    time_limit=max(31, settings.webhook_delivery_lease_seconds - 1),
)
def process_webhook_delivery(self, job_id: str, workspace_id: str) -> dict:
    """Process one webhook delivery; repeated delivery is safe."""

    return _process_delivery_job(job_id, workspace_id)
