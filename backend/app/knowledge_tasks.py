"""Celery task entry points for knowledge jobs."""

from __future__ import annotations

from app.celery_app import celery_app
from app.core.config import get_settings
from app.knowledge_indexes import process_index_job
from app.knowledge_jobs import process_job

settings = get_settings()


@celery_app.task(
    name="oneone.knowledge.process_job",
    bind=True,
    max_retries=0,
    acks_late=True,
)
def process_knowledge_job(self, job_id: str, workspace_id: str) -> dict:
    """Process one durable job; repeated delivery is safe."""

    return process_job(job_id, workspace_id)


@celery_app.task(
    name="oneone.knowledge.process_index_job",
    bind=True,
    max_retries=0,
    acks_late=True,
    soft_time_limit=max(30, settings.knowledge_index_build_lease_seconds - 5),
    time_limit=max(31, settings.knowledge_index_build_lease_seconds - 1),
)
def process_knowledge_index_job(self, job_id: str, workspace_id: str) -> dict:
    """Build and activate one immutable workspace index version."""

    return process_index_job(job_id, workspace_id)
