"""Celery application for durable knowledge ingestion.

Redis is the broker; PostgreSQL is the source of truth for accepted work. A
worker may receive the same message more than once. The job row, not the
message, decides whether work is still claimable.
"""

from __future__ import annotations

from celery import Celery

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "oneone",
    broker=settings.redis_url or "memory://",
    include=["app.knowledge_tasks"],
)

celery_app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_serializer="json",
    result_backend=None,
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_soft_time_limit=settings.knowledge_job_lease_seconds - 5,
    task_time_limit=settings.knowledge_job_lease_seconds - 1,
    broker_connection_retry_on_startup=True,
    broker_transport_options={
        "socket_connect_timeout": 3,
        "socket_timeout": 3,
        "visibility_timeout": 3600,
    },
    task_routes={"oneone.knowledge.process_job": {"queue": "knowledge"}},
    task_default_queue="knowledge",
)
