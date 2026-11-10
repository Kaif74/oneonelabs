"""Celery task entry points for knowledge jobs."""

from __future__ import annotations

from app.celery_app import celery_app
from app.knowledge_jobs import process_job


@celery_app.task(
    name="oneone.knowledge.process_job",
    bind=True,
    max_retries=0,
    acks_late=True,
)
def process_knowledge_job(self, job_id: str, workspace_id: str) -> dict:
    """Process one durable job; repeated delivery is safe."""

    return process_job(job_id, workspace_id)
